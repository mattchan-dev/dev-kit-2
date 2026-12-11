"""The live dashboard: a read-only, token-protected page on the local network.

Reused from the old kit's qa_dashboard.py (private token file, write_private, health(), scrubbed log tails), cut down
to the 2.0 queues: holders and waiters of every queue, queue log tails, host health and the open PRs the runner last
saw (from refs/kit/status in each repo's gatekeeper workspace). It has one control, at the Owner's request: a button
per registered Runner host that runs `kit host switch <name>` (a POST that needs the same token).
"""
import hmac
import html
import http.server
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from typing import Any, Dict, List

from kit import host as hostmod, queues, secretguard

TAIL_LINES = 40


def config_dir() -> str:
    return os.environ.get("KIT_DASHBOARD_DIR") or os.path.expanduser("~/.config/kit-dashboard")


def write_private(path: str, text: str) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", dir=directory)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def load_token(folder: str) -> str:
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    path = os.path.join(folder, "token")
    if os.path.exists(path):
        token = open(path).read().strip()
        if len(token) >= 24:
            return token
    token = secrets.token_urlsafe(24)
    write_private(path, token + "\n")
    return token


def health() -> Dict[str, Any]:
    found: Dict[str, Any] = {"cpus": os.cpu_count(), "load": None, "simulators": None}
    try:
        found["load"] = [round(x, 2) for x in os.getloadavg()]
    except OSError:
        pass
    if shutil.which("xcrun"):
        proc = subprocess.run(["xcrun", "simctl", "list", "devices", "booted", "-j"], capture_output=True, text=True, timeout=10)
        if proc.returncode == 0:
            found["simulators"] = [d.get("name") for ds in json.loads(proc.stdout).get("devices", {}).values()
                                   for d in ds if d.get("state") == "Booted"]
    try:
        info = dict(re.findall(r"(\w+):\s+(\d+) kB", open("/proc/meminfo").read()))
        found["memory_free_mb"] = int(info["MemAvailable"]) // 1024
    except (OSError, KeyError, ValueError):
        pass
    return found


def queue_view(root: str) -> Dict[str, Any]:
    now = time.time()
    view = {q: {"slots": queues.slots(q), "holders": [], "waiters": []} for q in queues.QUEUES}
    for record in queues.all_meta(root):
        queue = record.get("queue") if record.get("queue") in view else "standard"
        row = {"command": secretguard.scrub(record.get("command") or ""), "by": secretguard.scrub(record.get("by") or ""),
               "user": record.get("user"), "check": record.get("check")}
        if record.get("state") == "running":
            row["seconds"] = round(now - (record.get("started_at") or now))
            view[queue]["holders"].append(row)
        else:
            row["seconds"] = round(now - (record.get("queued_at") or now))
            view[queue]["waiters"].append(row)
    return view


def log_tails(limit: int = 5) -> List[Dict[str, Any]]:
    folder = queues.log_dir()
    try:
        entries = sorted((e for e in os.scandir(folder) if e.name.startswith("queue-")), key=lambda e: e.stat().st_mtime, reverse=True)
    except OSError:
        return []
    tails = []
    for entry in entries[:limit]:
        with open(entry.path, "rb") as handle:
            text = handle.read()[-16384:].decode("utf-8", "replace")
        tails.append({"name": entry.name, "tail": secretguard.scrub("\n".join(text.splitlines()[-TAIL_LINES:]))})
    return tails


def registered_hosts(host: hostmod.Host) -> Dict[str, Any]:
    for row in host.repos():
        repo_dir = os.path.join(host.state_dir(), re.sub(r"[^A-Za-z0-9._-]", "_", row.name), "repo")
        if os.path.isdir(repo_dir):
            proc = subprocess.run(["git", "show", "refs/kit/hosts:hosts.json"], cwd=repo_dir, capture_output=True, text=True)
            if proc.returncode == 0:
                try:
                    return json.loads(proc.stdout)
                except ValueError:
                    pass
    return {"hosts": {}, "active": None}


def repo_status(host: hostmod.Host) -> List[Dict[str, Any]]:
    found = []
    for row in host.repos():
        repo_dir = os.path.join(host.state_dir(), re.sub(r"[^A-Za-z0-9._-]", "_", row.name), "repo")
        proc = subprocess.run(["git", "show", "refs/kit/status:status.json"], cwd=repo_dir, capture_output=True, text=True) \
            if os.path.isdir(repo_dir) else None
        if proc is not None and proc.returncode == 0:
            try:
                found.append(json.loads(proc.stdout))
            except ValueError:
                pass
    return found


def snapshot() -> Dict[str, Any]:
    host = hostmod.load()
    return {"time": time.time(), "queues": queue_view(queues.queue_dir()), "logs": log_tails(), "health": health(),
            "repos": repo_status(host), "hosts": registered_hosts(host)}


def render_html(data: Dict[str, Any], token: str = "") -> str:
    esc = lambda value: html.escape(str(value))
    parts = ["<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=5><title>kit dashboard</title>",
             "<style>body{font:14px system-ui;margin:1em}pre{background:#f4f4f4;padding:.5em;overflow:auto}</style>",
             "<h1>kit dashboard</h1><p>Read-only. Load %s.</p>" % esc(data["health"].get("load"))]
    registry = data.get("hosts") or {}
    parts.append("<h2>Runner hosts</h2><p>Active: %s (%s)</p>" % (esc(registry.get("active")), esc(registry.get("state", ""))))
    for name in sorted(registry.get("hosts", {})):
        if name != registry.get("active"):
            parts.append("<form method=post action=/switch><input type=hidden name=token value='%s'><input type=hidden name=to "
                         "value='%s'><button>Make %s the active host</button></form>" % (esc(token), esc(name), esc(name)))
    for name, queue in data["queues"].items():
        parts.append("<h2>%s queue: %d/%d busy, %d waiting</h2><ul>" % (esc(name), len(queue["holders"]), queue["slots"], len(queue["waiters"])))
        parts += ["<li>running %ss: %s (%s)</li>" % (esc(h["seconds"]), esc(h["command"]), esc(h["by"])) for h in queue["holders"]]
        parts += ["<li>waiting %ss: %s (%s)</li>" % (esc(w["seconds"]), esc(w["command"]), esc(w["by"])) for w in queue["waiters"]]
        parts.append("</ul>")
    for repo in data["repos"]:
        poll = repo.get("last_poll", {})
        parts.append("<h2>%s</h2><p>kit %s, main %s; checked %s; merged %s; waiting %s</p>" % (
            esc(repo.get("repo")), esc(repo.get("kit_version")), esc(str(repo.get("tip"))[:10]), esc(poll.get("checked")),
            esc(poll.get("merged")), esc(poll.get("waiting", []))))
        flagged = [f["feature"] for f in repo.get("flaky", []) if f.get("flagged")]
        if flagged:
            parts.append("<p><b>Flaky (retries over the limit):</b> %s</p>" % esc(", ".join(flagged)))
        parts.append(repo_view_html(repo))
    for log in data["logs"]:
        parts.append("<h3>%s</h3><pre>%s</pre>" % (esc(log["name"]), esc(log["tail"])))
    return "".join(parts)


def repo_view_html(repo: Dict[str, Any]) -> str:
    """Release 4 repo view: each PR's certificate, failing and flaky checks, sign-off items; compliance; stats; auto-merge.
    Built only from refs/kit/status, so any agent can regenerate it (`kit dashboard --repo-view`)."""
    esc = lambda value: html.escape(str(value))
    todos = repo.get("todos")
    parts = ["<h3>Repo view</h3><p>%s</p>" % ("Compliant: the to-do list is empty." if not todos else
                                               "<b>Not compliant</b>: %s to-do items left." % esc(todos))]
    parts.append("<table border=1 cellpadding=4><tr><th>PR</th><th>Full check</th><th>Failing</th><th>Flaky</th>"
                 "<th>Peer review</th><th>Waiting in the sign-off box</th></tr>")
    for pr in (repo.get("last_poll") or {}).get("prs", []):
        parts.append("<tr><td>#%s %s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            esc(pr["pr"]), esc(pr["title"]), "passed, certified" if pr["certificate"] else ("passed" if pr["ok"] else "failed"),
            esc(", ".join(pr["failing"]) or "-"), esc(", ".join(pr["flaky"]) or "-"), esc(", ".join(pr["reviews"]) or "-"),
            esc("; ".join(pr["sign_off"]) or "-")))
    parts.append("</table>")
    stats = repo.get("stats") or {}
    if stats:
        parts.append("<p>Stats: %s</p>" % esc(", ".join("%s %s" % (k.replace("_", " "), "-" if v is None else v) for k, v in sorted(stats.items()))))
    auto = repo.get("auto_merge")
    if auto:
        from kit import automation
        parts.append("<pre>%s</pre>" % esc("\n".join(automation.render_auto_merge(auto))))
    return "".join(parts)


def switch_command(name: str) -> List[str]:
    from kit import runner
    pyz = runner.running_pyz()
    return [sys.executable] + ([pyz] if pyz else ["-m", "kit"]) + ["host", "switch", name]


def make_handler(token: str):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args) -> None:
            return

        def do_POST(self) -> None:
            length = min(int(self.headers.get("Content-Length") or 0), 4096)
            form = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
            given = form.get("token", [""])[0]
            name = form.get("to", [""])[0]
            if urllib.parse.urlparse(self.path).path != "/switch" or not hmac.compare_digest(given.encode(), token.encode()) \
                    or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", name):
                self.send_response(403)
                self.end_headers()
                return
            proc = subprocess.run(switch_command(name), capture_output=True, text=True, timeout=120)
            self.send_response(200 if proc.returncode == 0 else 500)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(secretguard.scrub(proc.stdout + proc.stderr).encode())

        def do_GET(self) -> None:
            url = urllib.parse.urlparse(self.path)
            given = urllib.parse.parse_qs(url.query).get("token", [""])[0] or self.headers.get("X-Kit-Token", "")
            cookie = re.search(r"kit_token=([A-Za-z0-9_-]+)", self.headers.get("Cookie", ""))
            given = given or (cookie.group(1) if cookie else "")
            if not hmac.compare_digest(given.encode(), token.encode()):
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b"token needed")
                return
            data = snapshot()
            body = json.dumps(data).encode() if url.path == "/status.json" else render_html(data, token).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json" if url.path == "/status.json" else "text/html; charset=utf-8")
            self.send_header("Set-Cookie", "kit_token=%s; HttpOnly; SameSite=Strict" % token)
            self.end_headers()
            self.wfile.write(body)
    return Handler


def serve(port: int, bind: str = "0.0.0.0") -> None:
    token = load_token(config_dir())
    write_private(os.path.join(config_dir(), "url.txt"), "http://<this host's LAN address>:%d/?token=%s\n" % (port, token))
    print("dashboard on port %d; the bookmark with its token is in %s/url.txt" % (port, config_dir()), file=sys.stderr)
    http.server.ThreadingHTTPServer((bind, port), make_handler(token)).serve_forever()
