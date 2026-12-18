"""Feature proof for "dashboard open anywhere": runs `kit dashboard` like the Owner would, on a real local dashboard.

The "ThinkPad" is this machine: a real `kit dashboard --serve` owned (in the story) by the gatekeeper user, with fake
ssh, sudo, tailscale and browser from remote_fakes.py. Saves the terminal transcript (tokens redacted) and, when
Chrome is found, a screenshot of the dashboard opened through the tunnel, to KIT_EVIDENCE_DIR.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

import remote_fakes

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TARGET = "tester@thinkpad"
CHROME_CANDIDATES = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                     "/Applications/Chromium.app/Contents/MacOS/Chromium", "/opt/pw-browsers/chromium")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def redact(text: str) -> str:
    return re.sub(r"token=[A-Za-z0-9_-]+", "token=REDACTED", text)


def find_chrome() -> str:
    for path in [os.environ.get("KIT_CHROME", "")] + list(CHROME_CANDIDATES):
        if path and os.access(path, os.X_OK):
            return path
    return next((found for found in map(shutil.which, ("google-chrome", "chromium", "chromium-browser")) if found), "")


class Proof:
    def __init__(self, work: str, evidence: str):
        self.work, self.evidence, self.failures, self.transcript = work, evidence, [], []

    def expect(self, label: str, ok: bool, seen) -> None:
        print("%s  %s (saw %s)" % ("ok  " if ok else "FAIL", label, redact(str(seen))))
        if not ok:
            self.failures.append(label)

    def kit(self, where: str, env: dict, args: list):
        proc = subprocess.run([sys.executable, "-m", "kit"] + args, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120)
        self.transcript.append("%s$ kit %s\nstdout:\n%sstderr:\n%s(exit %d)\n" % (where, " ".join(args), proc.stdout, proc.stderr,
                                                                                  proc.returncode))
        return proc

    def opened(self) -> list:
        path = os.path.join(self.work, "opened.txt")
        return open(path).read().split() if os.path.exists(path) else []


def main() -> int:
    evidence = os.environ.get("KIT_EVIDENCE_DIR")
    if not evidence:
        print("KIT_EVIDENCE_DIR is not set: run this through `kit test-drive`")
        return 2
    os.makedirs(evidence, exist_ok=True)
    work = tempfile.mkdtemp(prefix="kit-open-anywhere-proof-")
    port, local = free_port(), free_port()
    served = os.path.join(work, "service-dashboard")
    base = {k: v for k, v in os.environ.items() if not k.startswith("KIT_")}
    base.update(PYTHONPATH=os.path.join(ROOT, "src"), HOME=work, KIT_HOST_CONFIG=os.path.join(work, "none"),
                KIT_QUEUE_DIR=os.path.join(work, "queue"), KIT_QUEUE_LOG_DIR=os.path.join(work, "logs"))
    server = subprocess.Popen([sys.executable, "-m", "kit", "dashboard", "--serve", "--port", str(port)], cwd=ROOT,
                              env=dict(base, KIT_DASHBOARD_DIR=served), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    proof = Proof(work, evidence)
    try:
        for _ in range(100):
            if os.path.exists(os.path.join(served, "url.txt")):
                break
            time.sleep(0.1)
        served_url = open(os.path.join(served, "url.txt")).read().strip()
        token = served_url.split("token=")[1]
        fakes = remote_fakes.make_fakes(work, os.path.join(served, "url.txt"))
        remote = json.loads(fakes["FAKE_REMOTE_ENV"])
        thinkpad = dict(base, **{k: v for k, v in remote.items() if k != "PATH"})
        thinkpad.update(PATH=remote["PATH"], BROWSER=fakes["BROWSER"])
        mac = dict(base, **fakes)
        mac["KIT_DASHBOARD_DIR"] = os.path.join(work, "mac-dashboard")

        got = proof.kit("thinkpad ", thinkpad, ["dashboard", "--print-url", "--port", str(port)])
        proof.expect("--print-url reads the service's address with sudo and prints only it",
                     got.returncode == 0 and got.stdout == served_url + "\n" and "sudo" in got.stderr, got.stdout.strip())
        got = proof.kit("thinkpad ", thinkpad, ["dashboard", "--port", str(port)])
        proof.expect("kit dashboard opens the browser and prints the address on its own line",
                     got.returncode == 0 and "Opened it in your browser" in got.stdout and "\n  %s\n" % served_url in got.stdout
                     and proof.opened() == [served_url], got.stdout.splitlines()[-2:])

        tunnel_url = "http://127.0.0.1:%d/?token=%s" % (local, token)
        got = proof.kit("mac ", mac, ["dashboard", "--remote", TARGET, "--port", str(port), "--local-port", str(local)])
        proof.expect("--remote opens the ThinkPad dashboard through a tunnel on the Mac",
                     got.returncode == 0 and got.stdout.endswith("  %s\n" % tunnel_url) and proof.opened()[-1] == tunnel_url
                     and "[sudo] password" in got.stderr and "Started a tunnel" in got.stderr, got.stdout.splitlines()[-1:])
        page = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(tunnel_url, timeout=10).read().decode()
        proof.expect("the tunnel serves the real dashboard", "#0d1117" in page and "id=repos" in page, "%d bytes" % len(page))
        got = proof.kit("mac ", mac, ["dashboard", "--remote", TARGET, "--port", str(port), "--local-port", str(local), "--print-url"])
        proof.expect("a second --remote reuses the tunnel",
                     got.returncode == 0 and got.stdout == tunnel_url + "\n" and "Reusing the tunnel" in got.stderr
                     and len([c for c in remote_fakes.calls(work) if c[0] == "ssh" and "-L" in c]) == 1, got.stderr.strip().splitlines()[-1:])

        got = proof.kit("mac ", mac, ["dashboard", "--remote", TARGET, "--port", str(port), "--via-tailscale"])
        proof.expect("--via-tailscale says how to set up tailscale serve",
                     got.returncode == 1 and "tailscale serve --bg %d" % port in got.stderr
                     and got.stdout.endswith("  https://%s/?token=%s\n" % (remote_fakes.TAILNET_NAME, token)),
                     got.stderr.splitlines()[-1:] + got.stdout.splitlines()[-1:])
        remote["FAKE_TAILSCALE_SERVE"] = str(port)
        mac["FAKE_REMOTE_ENV"] = json.dumps(remote)
        tailnet_url = "https://%s/?token=%s" % (remote_fakes.TAILNET_NAME, token)
        got = proof.kit("mac ", mac, ["dashboard", "--remote", TARGET, "--port", str(port), "--via-tailscale"])
        proof.expect("--via-tailscale opens the tailnet address",
                     got.returncode == 0 and got.stdout.endswith("  %s\n" % tailnet_url) and proof.opened()[-1] == tailnet_url,
                     got.stdout.splitlines()[-1:])

        chrome = find_chrome()
        if chrome:
            shot = os.path.join(evidence, "01-mac-dashboard-through-tunnel.png")
            subprocess.run([chrome, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                            "--user-data-dir=" + os.path.join(work, "chrome"), "--window-size=1280,900", "--screenshot=" + shot,
                            tunnel_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
            proof.expect("screenshot of the dashboard opened through the tunnel", os.path.exists(shot), os.path.basename(shot))
        else:
            print("note  no Chrome found: terminal transcript only")
    finally:
        with open(os.path.join(evidence, "terminal.log"), "w") as handle:
            handle.write(redact("\n".join(proof.transcript)))
        remote_fakes.stop_forwarders(work)
        server.terminate()
        server.wait(timeout=10)
        shutil.rmtree(work, ignore_errors=True)
    if proof.failures:
        print("%d checks failed: %s" % (len(proof.failures), "; ".join(proof.failures)))
        return 1
    print("dashboard open anywhere works; transcript in terminal.log")
    return 0


if __name__ == "__main__":
    sys.exit(main())
