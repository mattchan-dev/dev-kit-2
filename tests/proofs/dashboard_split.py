"""Feature proof for the dashboard split layout: drives the dashboard in headless Chrome like a user and saves screenshots.

Run by `kit test-drive` (the kit-settings `feature "dashboard split layout"` row) with KIT_EVIDENCE_DIR set.
Chrome is found from KIT_CHROME, the macOS app, or google-chrome / chromium on PATH. Standard library only.
"""
import base64
import json
import os
import re
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WIDE, NARROW, HEIGHT = 1440, 800, 900
LOG_LINES = 400
CHROME_CANDIDATES = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                     "/Applications/Chromium.app/Contents/MacOS/Chromium", "/opt/pw-browsers/chromium")


class ProofFailed(Exception):
    pass


def find_chrome() -> str:
    for path in [os.environ.get("KIT_CHROME", "")] + list(CHROME_CANDIDATES):
        if path and os.access(path, os.X_OK):
            return path
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    raise ProofFailed("no Chrome found: this proof drives the dashboard in Chrome, so the machine that runs it needs Google Chrome or Chromium (or KIT_CHROME set to its binary)")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def redact(text: str) -> str:
    return re.sub(r"token=[A-Za-z0-9_-]+", "token=REDACTED", text)


class Chrome:
    """Headless Chrome driven over --remote-debugging-pipe (fd 3 in, fd 4 out, NUL-separated JSON)."""

    def __init__(self, binary: str, profile: str):
        to_chrome_read, self.to_chrome = os.pipe()
        self.from_chrome, from_chrome_write = os.pipe()

        def wire_pipes():
            high_in, high_out = os.dup(to_chrome_read), os.dup(from_chrome_write)
            os.dup2(high_in, 3)
            os.dup2(high_out, 4)

        flags = [binary, "--headless=new", "--remote-debugging-pipe", "--user-data-dir=" + profile,
                 "--no-first-run", "--no-default-browser-check", "--disable-gpu"]
        if os.geteuid() == 0:
            flags.append("--no-sandbox")
        self.proc = subprocess.Popen(flags + ["about:blank"],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     preexec_fn=wire_pipes, pass_fds=(3, 4))
        os.close(to_chrome_read)
        os.close(from_chrome_write)
        self.buffer, self.next_id, self.session = b"", 1, None
        target = self.send("Target.createTarget", {"url": "about:blank"})["targetId"]
        self.session = self.send("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
        self.send("Page.enable")
        self.send("Runtime.enable")

    def send(self, method: str, params=None, timeout: float = 20.0):
        message_id, self.next_id = self.next_id, self.next_id + 1
        message = {"id": message_id, "method": method, "params": params or {}}
        if self.session:
            message["sessionId"] = self.session
        os.write(self.to_chrome, json.dumps(message).encode() + b"\0")
        deadline = time.time() + timeout
        while True:
            while b"\0" in self.buffer:
                raw, self.buffer = self.buffer.split(b"\0", 1)
                reply = json.loads(raw)
                if reply.get("id") == message_id:
                    if "error" in reply:
                        raise ProofFailed("%s failed: %s" % (method, reply["error"].get("message")))
                    return reply.get("result", {})
            left = deadline - time.time()
            if left <= 0 or not select.select([self.from_chrome], [], [], left)[0]:
                raise ProofFailed("Chrome did not answer %s within %ds" % (method, timeout))
            chunk = os.read(self.from_chrome, 1 << 20)
            if not chunk:
                raise ProofFailed("Chrome exited while waiting for %s" % method)
            self.buffer += chunk

    def evaluate(self, expression: str):
        return self.send("Runtime.evaluate", {"expression": expression, "returnByValue": True})["result"].get("value")

    def viewport(self, width: int, height: int) -> None:
        self.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": 2, "mobile": False})

    def load(self, url: str) -> None:
        self.send("Page.navigate", {"url": url})
        deadline = time.time() + 15
        while time.time() < deadline:
            if self.evaluate("document.readyState==='complete'&&!!document.getElementById('splitter')"):
                time.sleep(0.5)
                return
            time.sleep(0.2)
        raise ProofFailed("the dashboard page did not load: " + redact(url))

    def mouse(self, kind: str, x: float, y: float, clicks: int = 1) -> None:
        self.send("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "clickCount": clicks,
                                               "buttons": 0 if kind == "mouseReleased" else 1})

    def screenshot(self, path: str) -> None:
        with open(path, "wb") as handle:
            handle.write(base64.b64decode(self.send("Page.captureScreenshot", {"format": "png"})["data"]))

    def close(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()


GEOMETRY = """(()=>{const box=id=>document.getElementById(id).getBoundingClientRect();
const panes=document.querySelector('.panes').getBoundingClientRect(),bar=box('splitter'),repos=box('repos'),logs=box('logs');
const tail=document.getElementById('tail').textContent.split('\\n');
return {panesLeft:panes.left,panesWidth:panes.width,barX:bar.left+bar.width/2,barY:bar.top+bar.height/2,
barShown:getComputedStyle(document.getElementById('splitter')).display!=='none',
reposPercent:Math.round(repos.width/panes.width*100),saved:localStorage.getItem('kit-dashboard-split'),
reposBottom:repos.bottom,logsTop:logs.top,logsBottom:logs.bottom,windowHeight:innerHeight,
tailLines:tail.length,tailFirst:tail[0],tailLast:tail[tail.length-1]}})()"""


class Proof:
    def __init__(self, chrome: Chrome, evidence: str):
        self.chrome, self.evidence, self.failures = chrome, evidence, []

    def expect(self, label: str, ok: bool, seen) -> None:
        print("%s  %s (saw %s)" % ("ok  " if ok else "FAIL", label, seen))
        if not ok:
            self.failures.append(label)

    def geometry(self):
        return self.chrome.evaluate(GEOMETRY)

    def drag_to(self, fraction: float) -> None:
        start = self.geometry()
        x_to = start["panesLeft"] + start["panesWidth"] * fraction
        self.chrome.mouse("mousePressed", start["barX"], start["barY"])
        for step in range(1, 11):
            self.chrome.mouse("mouseMoved", start["barX"] + (x_to - start["barX"]) * step / 10, start["barY"])
        self.chrome.mouse("mouseReleased", x_to, start["barY"])
        time.sleep(0.2)

    def double_click_divider(self) -> None:
        at = self.geometry()
        for clicks in (1, 2):
            self.chrome.mouse("mousePressed", at["barX"], at["barY"], clicks)
            self.chrome.mouse("mouseReleased", at["barX"], at["barY"], clicks)
        time.sleep(0.2)

    def shot(self, name: str) -> None:
        self.chrome.screenshot(os.path.join(self.evidence, name))

    def run(self, url: str) -> None:
        self.chrome.viewport(WIDE, HEIGHT)
        self.chrome.load(url)
        seen = self.geometry()
        self.shot("01-wide-1440-default-60.png")
        self.expect("wide: Open PRs pane starts at 60%", seen["reposPercent"] == 60, "%d%%" % seen["reposPercent"])
        self.expect("wide: divider shown", seen["barShown"], seen["barShown"])
        self.expect("wide: both panes reach the bottom edge", seen["logsBottom"] >= seen["windowHeight"] - 24
                    and abs(seen["reposBottom"] - seen["logsBottom"]) < 1, "bottom %d of %d" % (seen["logsBottom"], seen["windowHeight"]))
        first = LOG_LINES - 150 + 1
        self.expect("logs show the last 150 lines", seen["tailLines"] == 150 and seen["tailFirst"] == "proof log line %d" % first
                    and seen["tailLast"] == "proof log line %d" % LOG_LINES, "%d lines from %r" % (seen["tailLines"], seen["tailFirst"]))
        self.drag_to(0.95)
        seen = self.geometry()
        self.shot("02-wide-drag-right-clamped-75.png")
        self.expect("drag far right stops at 75%", seen["reposPercent"] == 75, "%d%%" % seen["reposPercent"])
        self.drag_to(0.05)
        seen = self.geometry()
        self.shot("03-wide-drag-left-clamped-30.png")
        self.expect("drag far left stops at 30%", seen["reposPercent"] == 30, "%d%%" % seen["reposPercent"])
        self.drag_to(0.45)
        self.chrome.load(url)
        seen = self.geometry()
        self.shot("04-wide-after-reload-kept-45.png")
        self.expect("reload keeps the chosen 45%", seen["reposPercent"] == 45 and seen["saved"] == "45", "%d%%" % seen["reposPercent"])
        self.double_click_divider()
        seen = self.geometry()
        self.shot("05-wide-double-click-reset-60.png")
        self.expect("double-click resets to 60% and forgets the choice", seen["reposPercent"] == 60 and seen["saved"] is None,
                    "%d%%, saved=%s" % (seen["reposPercent"], seen["saved"]))
        self.chrome.viewport(NARROW, HEIGHT)
        self.chrome.load(url)
        seen = self.geometry()
        self.shot("06-narrow-800-stacked.png")
        self.expect("narrow: divider hidden", not seen["barShown"], seen["barShown"])
        self.expect("narrow: Logs stacked under Open PRs", seen["logsTop"] > seen["reposBottom"],
                    "logs top %d, PRs bottom %d" % (seen["logsTop"], seen["reposBottom"]))


def start_dashboard(work: str, port: int):
    logs = os.path.join(work, "logs")
    os.makedirs(logs)
    with open(os.path.join(logs, "queue-proof-long-run.log"), "w") as handle:
        handle.write("".join("proof log line %d\n" % n for n in range(1, LOG_LINES + 1)))
    env = {k: v for k, v in os.environ.items() if not k.startswith("KIT_")}
    env.update(PYTHONPATH=os.path.join(ROOT, "src"), KIT_DASHBOARD_DIR=os.path.join(work, "dashboard"),
               KIT_QUEUE_DIR=os.path.join(work, "queue"), KIT_QUEUE_LOG_DIR=logs, KIT_HOST_CONFIG=os.path.join(work, "none"))
    command = [sys.executable, "-m", "kit", "dashboard", "--no-open", "--port", str(port)]
    server = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    first = [server.stdout.readline() for _ in range(3)]
    url = next((line.strip() for line in first if line.strip().startswith("http://")), "")
    if not url:
        server.terminate()
        raise ProofFailed("kit dashboard --no-open printed no address: " + redact("".join(first)))
    again = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    transcript = ("$ kit dashboard --no-open   (nothing running)\n%s\n$ kit dashboard --no-open   (already running)\n%s"
                  % ("".join(first), again.stdout + again.stderr))
    return server, url, again, transcript


def main() -> int:
    evidence = os.environ.get("KIT_EVIDENCE_DIR")
    if not evidence:
        print("KIT_EVIDENCE_DIR is not set: run this through `kit test-drive`")
        return 2
    os.makedirs(evidence, exist_ok=True)
    work = tempfile.mkdtemp(prefix="kit-dashboard-proof-")
    server = chrome = None
    try:
        chrome_binary = find_chrome()
        port = free_port()
        server, url, again, transcript = start_dashboard(work, port)
        with open(os.path.join(evidence, "no-open.log"), "w") as handle:
            handle.write(redact(transcript))
        chrome = Chrome(chrome_binary, os.path.join(work, "chrome"))
        proof = Proof(chrome, evidence)
        proof.expect("--no-open prints the address when it starts the server", url.startswith("http://127.0.0.1:%d/?token=" % port), redact(url))
        proof.expect("--no-open prints the address when one is already running",
                     again.returncode == 0 and ("already running. Open it in a browser on this machine:\n  " + url) in again.stdout,
                     redact(again.stdout.strip()))
        proof.run(url)
    except ProofFailed as failed:
        print("FAIL  " + str(failed))
        return 1
    finally:
        if chrome:
            chrome.close()
        if server:
            server.terminate()
            server.wait(timeout=10)
        shutil.rmtree(work, ignore_errors=True)
    if proof.failures:
        print("%d of the dashboard checks failed: %s" % (len(proof.failures), "; ".join(proof.failures)))
        return 1
    print("dashboard split layout works; screenshots in " + evidence)
    return 0


if __name__ == "__main__":
    sys.exit(main())
