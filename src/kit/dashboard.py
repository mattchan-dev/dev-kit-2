"""The live dashboard: a read-only, token-protected page on the local network.

Reused from the old kit's qa_dashboard.py (private token file, write_private, health(), scrubbed log tails), cut down
to the 2.0 queues: holders and waiters of every queue, queue log tails, host health and the open PRs the runner last
saw (from refs/kit/status in each repo's gatekeeper workspace). It has one control, at the Owner's request: a button
per registered Runner host that runs `kit host switch <name>` (a POST that needs the same token).
"""
import codecs
import errno
import hmac
import html
import http.server
import json
import math
import os
import re
import secrets
import socket
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from typing import Any, Callable, Dict, List, Optional, Tuple

from kit import VERSION, errors, friendly, gitutil, host as hostmod, hostsetup, queues, runner, secretguard

TAIL_LINES = 150
TAIL_BYTES = 32768
SPLIT_DEFAULT, SPLIT_MIN, SPLIT_MAX = 60, 30, 75
STALE_POLL_SECONDS = 5 * hostsetup.POLL_EVERY_S
CLOCK_SLACK_SECONDS = 60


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


def swap_usage() -> Optional[Dict[str, float]]:
    """Swap in MB ({total, used}), or None when the OS does not say (reused from the v1 QA dashboard)."""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, timeout=5).stdout
            found = {k: float(v) for k, v in re.findall(r"(total|used|free)\s*=\s*([\d.]+)M", out)}
            return found or None
        info = dict(re.findall(r"(Swap\w+):\s+(\d+) kB", open("/proc/meminfo").read()))
        total, free = int(info["SwapTotal"]) / 1024, int(info["SwapFree"]) / 1024
        return {"total": round(total, 1), "used": round(total - free, 1)}
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        return None


_CACHE: Dict[str, Any] = {}


def cached(key: str, seconds: float, make: Callable[[], Any]) -> Any:
    """The page polls every few seconds; git lookups are redone at most this often."""
    found = _CACHE.get(key)
    if found is None or time.time() - found[0] > seconds:
        found = _CACHE[key] = (time.time(), make())
    return found[1]


def health() -> Dict[str, Any]:
    found: Dict[str, Any] = {"cpus": os.cpu_count(), "load": None, "simulators": None}
    try:
        found["load"] = [round(x, 2) for x in os.getloadavg()]
    except OSError:
        pass
    found["swap"] = swap_usage()
    if shutil.which("xcrun"):
        try:
            proc = subprocess.run(["xcrun", "simctl", "list", "devices", "booted", "-j"], capture_output=True, text=True, timeout=10)
            if proc.returncode == 0:
                found["simulators"] = [d.get("name") for ds in json.loads(proc.stdout).get("devices", {}).values()
                                       for d in ds if d.get("state") == "Booted"]
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    try:
        info = dict(re.findall(r"(\w+):\s+(\d+) kB", open("/proc/meminfo").read()))
        found["memory_free_mb"] = int(info["MemAvailable"]) // 1024
    except (OSError, KeyError, ValueError):
        pass
    return found


_HEALTH: Dict[str, Any] = {"at": 0.0, "value": None, "running": False}
_HEALTH_LOCK = threading.Lock()


def refresh_health() -> None:
    try:
        value = health()
    except Exception as exc:
        value = {"error": "%s: %s" % (type(exc).__name__, exc)}
    with _HEALTH_LOCK:
        _HEALTH.update(value=value, at=time.time(), running=False)


def latest_health(seconds: float = 15) -> Optional[Dict[str, Any]]:
    """The last host health found, at once; slow lookups (xcrun simctl) run in a background thread at most this often.
    None until the first lookup finishes."""
    with _HEALTH_LOCK:
        start = not _HEALTH["running"] and time.time() - _HEALTH["at"] > seconds
        if start:
            _HEALTH["running"] = True
        value = _HEALTH["value"]
    if start:
        try:
            threading.Thread(target=refresh_health, name="kit-dashboard-health", daemon=True).start()
        except RuntimeError:
            with _HEALTH_LOCK:
                _HEALTH["running"] = False
            raise
    return value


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


def log_tails(limit: int = 12) -> List[Dict[str, Any]]:
    folder = queues.log_dir()
    try:
        entries = sorted((e for e in os.scandir(folder) if e.name.startswith("queue-")), key=lambda e: e.stat().st_mtime, reverse=True)
    except OSError:
        return []
    tails = []
    for entry in entries[:limit]:
        with open(entry.path, "rb") as handle:
            start = max(0, os.fstat(handle.fileno()).st_size - TAIL_BYTES)
            handle.seek(max(0, start - 1))
            data = handle.read(TAIL_BYTES + 1)
        if start:
            data = data[data.find(b"\n") + 1:] if b"\n" in data else data[1:]
        lines = data.decode("utf-8", "replace").splitlines()
        tails.append({"name": entry.name, "tail": secretguard.scrub("\n".join(lines[-TAIL_LINES:]))})
    return tails


def registered_hosts(host: hostmod.Host) -> Dict[str, Any]:
    for row in host.repos():
        repo_dir = os.path.join(host.state_dir(), re.sub(r"[^A-Za-z0-9._-]", "_", row.name), "repo")
        if os.path.isdir(repo_dir):
            text = gitutil.show("refs/kit/hosts", "hosts.json", cwd=repo_dir)
            if text is not None:
                try:
                    return json.loads(text)
                except ValueError:
                    pass
    return {"hosts": {}, "active": None}


def repo_status(host: hostmod.Host) -> List[Dict[str, Any]]:
    found = []
    for row in host.repos():
        repo_dir = os.path.join(host.state_dir(), re.sub(r"[^A-Za-z0-9._-]", "_", row.name), "repo")
        text = gitutil.show("refs/kit/status", "status.json", cwd=repo_dir) if os.path.isdir(repo_dir) else None
        if text is not None:
            try:
                found.append(json.loads(text))
            except ValueError:
                pass
    return found


def snapshot() -> Dict[str, Any]:
    host = hostmod.load()
    try:
        with open(os.path.join(host.state_dir(), "audit.json")) as handle:
            warning = json.load(handle).get("warning", "")
    except (OSError, ValueError, AttributeError):
        warning = ""
    return {"warning": warning, "time": time.time(), "me": host.name(), "kit_version": VERSION, "queues": queue_view(queues.queue_dir()),
            "logs": log_tails(), "health": latest_health(15), "repos": cached("repos", 5, lambda: repo_status(host)),
            "hosts": cached("hosts", 5, lambda: registered_hosts(host))}


CSS = """
:root{color-scheme:dark;--bg:#0d1117;--card:#161b22;--line:#30363d;--fg:#e6edf3;--dim:#8b949e;--ok:#3fb950;--warn:#d29922;--bad:#f85149;--acc:#58a6ff;--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;--split:@DEF@%}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;padding:16px}
header{display:flex;justify-content:space-between;align-items:center;margin:0 0 12px;gap:12px;flex-wrap:wrap}
h1{font-size:18px;margin:0}h2{font-size:12px;text-transform:uppercase;letter-spacing:.07em;color:var(--dim);margin:0 0 4px}
h3{font-size:14px;margin:10px 0 4px}
.strip{display:grid;gap:12px;grid-template-columns:minmax(0,1fr);margin:0 0 12px}
.panes{display:flex;flex-direction:column;gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px;min-width:0;overflow:hidden}
.desc{color:var(--dim);font-size:12px;margin:0 0 8px}
.row{padding:6px 0;border-top:1px solid var(--line)}.row:first-of-type{border-top:0}
.cmd,pre,select,.mono{font-family:var(--mono)}.cmd{font-size:12px;word-break:break-all}
.dim{color:var(--dim);font-size:12px}.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}
.pill{display:inline-block;border:1px solid var(--line);border-radius:999px;padding:0 8px;font-size:12px;margin:0 4px 2px 0;background:#21262d}
.pill.ok{border-color:var(--ok)}.pill.warn{border-color:var(--warn)}.pill.bad{border-color:var(--bad)}
a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline}
table{border-collapse:collapse;width:100%;font-size:13px}th{color:var(--dim);font-weight:500;text-align:left}
td,th{border-top:1px solid var(--line);padding:5px 8px 5px 0;vertical-align:top}th{border-top:0}
pre{margin:8px 0 0;background:#010409;border:1px solid var(--line);border-radius:8px;padding:8px;font-size:12px;line-height:1.4;overflow:auto;white-space:pre-wrap;word-break:break-all}
#tail{max-height:70vh}select{width:100%;font-size:13px;background:#010409;color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:6px}
.loghead{display:flex;gap:12px;align-items:center}.loghead h2{margin:0;flex:none}.loghead select{flex:1;min-width:0}
button{background:#21262d;color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:4px 10px;font:inherit;cursor:pointer}button:hover{border-color:var(--acc)}
#badge{border-radius:999px;padding:1px 10px;font-size:12px;border:1px solid var(--line)}
#toast{font-size:12px;color:var(--dim)}
#splitter{display:none}
#repos{max-height:60vh;overflow:auto}
@media (min-width:600px){.strip{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (min-width:960px){
body{height:100vh;display:flex;flex-direction:column;overflow:hidden}
header{flex:none}
.strip{flex:none;grid-template-columns:repeat(4,minmax(0,1fr))}.strip>.card{max-height:28vh;overflow:auto}
.panes{flex:1;min-height:0;flex-direction:row;gap:0}
#repos{flex:0 0 var(--split);max-height:none}
#logs{flex:1 1 0;display:flex;flex-direction:column}
#tail{flex:1;max-height:none;min-height:0}
#splitter{display:block;flex:none;width:12px;cursor:col-resize;position:relative;touch-action:none}
#splitter::after{content:"";position:absolute;top:0;bottom:0;left:5px;width:2px;border-radius:2px;background:var(--line)}
#splitter:hover::after,#splitter:focus-visible::after,body.dragging #splitter::after{background:var(--acc)}
#splitter:focus{outline:none}
body.dragging{cursor:col-resize;user-select:none}
}
""".replace("@DEF@", str(SPLIT_DEFAULT))

QUEUE_BLURB = {"express": "Quick commands: many at once, each capped at a few seconds.",
               "standard": "Tests and checks: %s.",
               "heavy": "Builds and other big jobs: %s."}


def queue_blurb(name: str, slots: int) -> str:
    text = QUEUE_BLURB.get(name, "")
    return text % ("one at a time" if slots == 1 else "%d at a time" % slots) if "%s" in text else text

SCRIPT_TEMPLATE = """
"use strict";
const $=id=>document.getElementById(id);
let lastOk=0,serverOff=0,chosen=null;
function dur(s){s=Math.max(0,Math.round(s));const h=Math.floor(s/3600),m=Math.floor(s%3600/60),r=s%60;return h?h+"h "+m+"m":m?m+"m "+r+"s":r+"s";}
function badge(text,cls){const b=$("badge");b.textContent=text;b.className=cls;}
function showAge(){if(lastOk)$("age").textContent="updated "+dur(Date.now()/1000-lastOk)+" ago";}
function logs(files){
  const sel=$("logsel"),names=files.map(f=>f.name);
  if(sel.dataset.names!==names.join("\\n")){sel.replaceChildren();
    for(const f of files){const o=document.createElement("option");o.value=f.name;o.textContent=f.name;sel.append(o);}
    sel.dataset.names=names.join("\\n");}
  if(!chosen||!names.includes(chosen))chosen=names[0]||null;
  sel.value=chosen||"";
  const pre=$("tail"),f=files.find(x=>x.name===chosen),atEnd=pre.scrollHeight-pre.scrollTop-pre.clientHeight<40;
  const text=f?f.tail:"No queue logs yet.";
  if(pre.textContent!==text){pre.textContent=text;if(atEnd)pre.scrollTop=pre.scrollHeight;}
}
async function tick(){
  try{
    const r=await fetch("/status.json",{credentials:"same-origin",cache:"no-store"});
    if(r.status===403){badge("token needed: open the bookmark URL","bad");return;}
    const d=await r.json();
    for(const [id,body] of Object.entries(d.cards)){const e=$(id);if(e&&e.dataset.html!==body){e.innerHTML=body;e.dataset.html=body;}}
    logs(d.logs);lastOk=d.time;showAge();badge("live","ok");
  }catch(e){badge("offline (retrying)","bad");}
}
$("logsel").addEventListener("change",e=>{chosen=e.target.value;tick();});
const SPLIT_KEY="kit-dashboard-split",SPLIT_DEFAULT=@DEF@,SPLIT_MIN=@MIN@,SPLIT_MAX=@MAX@,bar=$("splitter");
function setSplit(p,save){p=Math.min(SPLIT_MAX,Math.max(SPLIT_MIN,Math.round(p)));
  document.documentElement.style.setProperty("--split",p+"%");bar.setAttribute("aria-valuenow",p);
  if(save){try{p===SPLIT_DEFAULT?localStorage.removeItem(SPLIT_KEY):localStorage.setItem(SPLIT_KEY,p);}catch(x){}}}
try{const saved=parseFloat(localStorage.getItem(SPLIT_KEY));if(saved)setSplit(saved,false);}catch(x){}
bar.addEventListener("pointerdown",e=>{e.preventDefault();bar.setPointerCapture(e.pointerId);document.body.classList.add("dragging");});
bar.addEventListener("pointermove",e=>{if(!bar.hasPointerCapture(e.pointerId))return;
  const r=bar.parentElement.getBoundingClientRect();setSplit((e.clientX-r.left)/r.width*100,false);});
const endDrag=e=>{if(!bar.hasPointerCapture(e.pointerId))return;bar.releasePointerCapture(e.pointerId);document.body.classList.remove("dragging");
  setSplit(parseFloat(bar.getAttribute("aria-valuenow")),true);};
bar.addEventListener("pointerup",endDrag);bar.addEventListener("pointercancel",endDrag);
bar.addEventListener("dblclick",()=>setSplit(SPLIT_DEFAULT,true));
bar.addEventListener("keydown",e=>{const now=parseFloat(bar.getAttribute("aria-valuenow"));
  const to={ArrowLeft:now-2,ArrowRight:now+2,Home:SPLIT_MIN,End:SPLIT_MAX,Enter:SPLIT_DEFAULT}[e.key];
  if(to!==undefined){e.preventDefault();setSplit(to,true);}});
document.addEventListener("submit",async e=>{
  if(!e.target.matches("form.switch"))return;e.preventDefault();$("toast").textContent="switching…";
  try{const r=await fetch("/switch",{method:"POST",body:new URLSearchParams(new FormData(e.target)),credentials:"same-origin"});
    $("toast").textContent=(await r.text()).trim()||("done ("+r.status+")");tick();}catch(x){$("toast").textContent="switch failed: "+x;}
});
tick();setInterval(tick,3000);setInterval(showAge,1000);
"""
SCRIPT = SCRIPT_TEMPLATE.replace("@DEF@", str(SPLIT_DEFAULT)).replace("@MIN@", str(SPLIT_MIN)).replace("@MAX@", str(SPLIT_MAX))


def _esc(value: Any) -> str:
    return html.escape(str(value))


def queue_body(name: str, queue: Dict[str, Any]) -> str:
    esc = _esc
    busy, slots, waiting = len(queue["holders"]), queue["slots"], len(queue["waiters"])
    out = ["<h2>%s</h2><div class=desc>%s</div>" % (esc(name), esc(queue_blurb(name, slots))),
           "<div><span class='%s'>%d/%d busy</span><span class='%s'>%d waiting</span></div>"
           % ("pill warn" if busy >= slots else "pill ok" if busy else "pill", busy, slots, "pill warn" if waiting else "pill", waiting)]
    for h in queue["holders"]:
        out.append("<div class=row><div class=cmd>%s</div><div class=dim>&#9654; running %ss &middot; %s</div></div>"
                   % (esc(h["command"]), esc(h["seconds"]), esc(h["by"])))
    for w in queue["waiters"]:
        out.append("<div class=row><div class=cmd>%s</div><div class='dim warn'>&#9203; waiting %ss &middot; %s</div></div>"
                   % (esc(w["command"]), esc(w["seconds"]), esc(w["by"])))
    if not busy and not waiting:
        out.append("<div class=dim>Idle.</div>")
    return "".join(out)


def host_body(data: Dict[str, Any], token: str) -> str:
    esc = _esc
    if data.get("health") is None:
        return "<h2>Host health</h2><div class=dim>checking&hellip;</div>" + hosts_part(data, token)
    health_data = data["health"]
    if health_data.get("error"):
        return ("<h2>Host health</h2><div class=bad>the health lookup failed: %s (it tries again in 15 s)</div>"
                % esc(health_data["error"])) + hosts_part(data, token)
    out = ["<h2>Host health</h2>"]
    load, cpus = health_data.get("load"), health_data.get("cpus") or 1
    if load:
        per = load[0] / cpus
        out.append("<div class=%s>Load %s (%s cores)</div>" % ("bad" if per > 1.5 else "warn" if per > 1 else "ok",
                                                                esc(" / ".join(str(x) for x in load)), esc(cpus)))
    if health_data.get("memory_free_mb") is not None:
        out.append("<div>Memory free %s MB</div>" % esc(health_data["memory_free_mb"]))
    swap = health_data.get("swap")
    if swap:
        used = swap.get("used") or 0
        level = "bad" if used > 4096 else "warn" if used > 1024 else ""
        out.append("<div%s>Swap %d MB used of %d MB</div>" % (" class=" + level if level else "", used, swap.get("total") or 0))
    sims = health_data.get("simulators")
    out.append("<div>%s</div>" % ("Simulators: none (no Xcode)" if sims is None else "Booted simulators: %d" % len(sims)))
    out += ["<div class=dim>&bull; %s</div>" % esc(name) for name in sims or []]
    return "".join(out) + hosts_part(data, token)


def hosts_part(data: Dict[str, Any], token: str) -> str:
    esc = _esc
    registry = data.get("hosts") or {}
    out = ["<h3>Runner hosts</h3><div>Active: <b>%s</b> %s</div>" % (esc(registry.get("active") or "none"), esc(registry.get("state", "")))]
    out.append(runner_line(data.get("repos") or [], data["time"], str(registry.get("active") or "")))
    for name in sorted(registry.get("hosts", {})):
        if name != registry.get("active"):
            out.append("<form class=switch method=post action=/switch><input type=hidden name=token value='%s'>"
                       "<input type=hidden name=to value='%s'><button>Make %s the active host</button></form>"
                       % (esc(token), esc(name), esc(name)))
    return "".join(out)


def ago(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "%ds" % seconds
    if seconds < 3600:
        return "%dm" % (seconds // 60)
    return "%dh %dm" % (seconds // 3600, seconds % 3600 // 60)


def poll_time(repo: Dict[str, Any]) -> Optional[float]:
    try:
        value = float(repo.get("updated"))
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def stale(age: float) -> bool:
    return age > STALE_POLL_SECONDS


def runner_line(repos: List[Dict[str, Any]], now: float, active: str = "") -> str:
    polls = [(poll_time(r), str((r.get("last_poll") or {}).get("host") or "")) for r in repos if isinstance(r, dict)]
    polls = [p for p in polls if p[0] is not None]
    ahead = [p for p in polls if now - p[0] < -CLOCK_SLACK_SECONDS]
    usable = [p for p in polls if p not in ahead]
    out = []
    if usable:
        updated, host = max(usable, key=lambda poll: poll[0])
        who, age = _esc("Runner " + host if host else "Runner"), now - updated
        if stale(age):
            out.append("<div class=bad><b>%s last polled %s ago</b>: its poll job may have stopped. On %s run "
                       "<code>kit host check</code> and look at the kit jobs (<code>launchctl list | grep kit</code> on macOS, "
                       "<code>systemctl list-timers | grep kit</code> on Linux)</div>" % (who, ago(age), _esc(host or "the Runner host")))
        else:
            out.append("<div class=ok>%s last polled %s ago</div>" % (who, ago(age)))
        if active and host and host != active:
            out.append("<div class=warn>The last poll came from %s, but the active host is %s: check %s's poll job, or make %s "
                       "the active host</div>" % (_esc(host), _esc(active), _esc(active), _esc(host)))
    elif not ahead:
        out.append("<div class=bad>Runner: no poll recorded yet</div>")
    if ahead:
        out.append("<div class=warn>%d repo status%s a poll time up to %s ahead of this machine's clock; check both clocks</div>"
                   % (len(ahead), " has" if len(ahead) == 1 else "es have", ago(max(p[0] for p in ahead) - now)))
    return "".join(out)


def repo_poll_age(repo: Dict[str, Any], now: float) -> str:
    updated = poll_time(repo)
    if updated is None:
        return "<span class=bad>no poll time in its status</span>"
    age = now - updated
    if age < -CLOCK_SLACK_SECONDS:
        return "<span class=warn>polled %s ahead of this clock</span>" % ago(-age)
    return "<span class=%s>polled %s ago</span>" % ("bad" if stale(age) else "ok", ago(age))


def standby_line(repo: Dict[str, Any], me: str, active: str, now: float) -> str:
    """On a host that is not the active Runner: the active host's status fetched from origin, or this host's own old one."""
    updated = poll_time(repo)
    when = "no date" if updated is None else "%s, %s ago" % (time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(updated)), ago(max(0.0, now - updated)))
    poller = str((repo.get("last_poll") or {}).get("host") or "")
    if poller and poller != me:
        return ("<div class=dim>Standby host %s is not the active Runner: this is %s's status, from %s.</div>"
                % (_esc(me), _esc(poller), _esc(when)))
    return ("<div class=warn><b>Standby host %s is not the active Runner: this data is old, from %s.</b> The active Runner is %s; "
            "open its dashboard (<code>kit dashboard --remote &lt;user&gt;@%s</code>) for current status.</div>"
            % (_esc(me), _esc(when), _esc(active), _esc(active)))


def poll_counts(poll: Dict[str, Any]) -> str:
    """The last poll's checked and merged PRs as counts; the Runner records them as lists, older status files as numbers.
    A PR whose full check stopped at the merge step needs an update from main, which is not a failure of its own."""
    def count(value: Any) -> int:
        return value if isinstance(value, int) and not isinstance(value, bool) else len(value) if isinstance(value, list) else 0

    def prs(n: int) -> str:
        return "%d PR%s" % (n, "" if n == 1 else "s")

    checked = poll.get("checked")
    text = "checked %s" % prs(count(checked))
    if isinstance(checked, list) and checked:
        rows = [c for c in checked if isinstance(c, dict)]
        update = len([c for c in rows if c.get("needs_update")])
        failed = len([c for c in rows if not c.get("ok") and not c.get("needs_update")])
        parts = ["%d passed" % len([c for c in rows if c.get("ok")])]
        parts += ["%d failed" % failed] if failed else []
        parts += ["%d %s an update from main" % (update, "needs" if update == 1 else "need")] if update else []
        text += ": " + ", ".join(parts)
    return "%s &middot; merged %s" % (text, prs(count(poll.get("merged"))))


def repo_section(repo: Dict[str, Any], now: Optional[float] = None, me: str = "", active: str = "") -> str:
    esc = _esc
    poll = repo.get("last_poll") or {}
    name = str(repo.get("repo"))
    standby = bool(me and active and me != active)
    own_old_data = standby and str(poll.get("host") or "") in ("", me)
    when = time.time() if now is None else now
    out = ["<div class=row><h3><a href='https://github.com/%s' target=_blank rel=noreferrer>%s</a></h3>" % (esc(name), esc(name)),
           standby_line(repo, me, active, when) if standby else "",
           "<div class=dim>kit %s &middot; main %s &middot; %slast poll: %s &middot; waiting %s</div>"
           % (esc(repo.get("kit_version")), esc(str(repo.get("tip"))[:10]), "" if own_old_data else repo_poll_age(repo, when) + " &middot; ",
              poll_counts(poll), esc(len(poll.get("waiting", []))))]
    for readiness in poll.get("reviewer_readiness", []):
        label = "%s %s: %s (advisory readiness)" % (readiness["tool"], readiness.get("version") or "unknown version",
                                                    "PASS" if readiness["ok"] else "FAIL")
        out.append("<div class=%s>%s%s</div>" % ("ok" if readiness["ok"] else "warn", esc(label),
                   esc(" — " + "; ".join(readiness["problems"])) if readiness.get("problems") else ""))
    flagged = [f["feature"] for f in repo.get("flaky", []) if f.get("flagged")]
    if flagged:
        out.append("<p class=warn><b>Flaky (retries over the limit):</b> %s</p>" % esc(", ".join(flagged)))
    out.append(repo_view_html(repo, name))
    out.append("</div>")
    return "".join(out)


def logs_body(data: Dict[str, Any]) -> str:
    """Server-rendered first paint (and the no-script view); the page script then drives the picker."""
    esc = _esc
    logs = data.get("logs") or []
    options = "".join("<option value='%s'>%s</option>" % (esc(l["name"]), esc(l["name"])) for l in logs)
    return "<div class=loghead><h2>Logs</h2><select id=logsel aria-label='Log file'>%s</select></div><pre id=tail>%s</pre>" % (options, esc(logs[0]["tail"]) if logs else "No queue logs yet.")


def cards(data: Dict[str, Any], token: str = "") -> Dict[str, str]:
    """The inner HTML of each live card by element id: one source of truth for the first paint and for /status.json."""
    data = dict(data, time=float(data.get("time") or time.time()))
    found = {"queue-" + name: queue_body(name, queue) for name, queue in data["queues"].items()}
    found["host"] = host_body(data, token)
    if data.get("warning"):
        found["host"] += "<div class=warn>%s</div>" % _esc(data["warning"])
    me, active = str(data.get("me") or ""), str((data.get("hosts") or {}).get("active") or "")
    found["repos"] = "<h2>Repos and open PRs</h2>" + ("".join(repo_section(r, data.get("time"), me, active) for r in data["repos"])
                                                      or "<div class=dim>No repo has published a status yet (the Runner writes one on every poll).</div>")
    return found


def render_html(data: Dict[str, Any], token: str = "") -> str:
    body = cards(data, token)
    strip = "".join("<div class=card id='queue-%s'>%s</div>" % (_esc(name), body["queue-" + name]) for name in data["queues"])
    strip += "<div class=card id=host>%s</div>" % body["host"]
    panes = ("<div class=card id=repos>%s</div><div id=splitter role=separator tabindex=0 aria-orientation=vertical aria-controls=repos "
             "aria-label='Resize the PR and log panes (double-click resets)' aria-valuemin=%d aria-valuemax=%d aria-valuenow=%d></div>"
             "<div class=card id=logs>%s</div>" % (body["repos"], SPLIT_MIN, SPLIT_MAX, SPLIT_DEFAULT, logs_body(data)))
    grid = "<div class=strip>%s</div><div class=panes>%s</div>" % (strip, panes)
    return ("<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            "<noscript><meta http-equiv=refresh content=5></noscript><title>kit dashboard</title><style>%s</style></head><body>"
            "<header><h1>kit dashboard <span class=dim>kit %s</span></h1><span><span id=age class=dim></span> <span id=badge class=dim>connecting&hellip;</span> "
            "<span id=toast></span></span></header>%s<script>%s</script></body></html>" % (CSS, _esc(VERSION), grid, SCRIPT))


def repo_view_page(repo: Dict[str, Any]) -> str:
    """One repo's view as a standalone page (`kit dashboard --repo-view`)."""
    return ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>%s</title>"
            "<style>%s</style><div class=card><h2>Repo view</h2>%s</div>" % (_esc(repo.get("repo")), CSS, repo_section(repo)))


def repo_view_html(repo: Dict[str, Any], name: str = "") -> str:
    """Release 4 repo view: each PR's certificate, failing and flaky checks, sign-off items; compliance; stats; auto-merge.
    Built only from refs/kit/status, so any agent can regenerate it (`kit dashboard --repo-view`)."""
    esc = _esc
    name = name or str(repo.get("repo") or "")
    todos = repo.get("todos")
    parts = ["<p class=%s>%s</p>" % (("ok", "Compliant: the to-do list is empty.") if not todos else
                                     ("bad", "<b>Not compliant</b>: %s to-do items left." % esc(todos)))]
    parts.append("<table><tr><th>PR</th><th>Full check</th><th>Failing</th><th>Flaky</th><th>Peer review</th>"
                 "<th>Waiting in the sign-off box</th></tr>")
    joined = lambda pr, key, sep: esc(sep.join(str(x) for x in pr.get(key) or []) or "-")
    for pr in (repo.get("last_poll") or {}).get("prs") or []:
        if not isinstance(pr, dict):
            continue
        verdict = ("ok", "passed, certified") if pr.get("certificate") else ("warn", "passed") if pr.get("ok") else \
            ("warn", "needs update from main") if pr.get("needs_update") else ("bad", "failed")
        parts.append("<tr><td>#%s <a href='https://github.com/%s/pull/%s' target=_blank rel=noreferrer>%s</a></td>"
                     "<td><span class='pill %s'>%s</span></td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
                         esc(pr.get("pr", "?")), esc(name), esc(pr.get("pr", "")), esc(pr.get("title", "")), verdict[0], verdict[1],
                         joined(pr, "failing", ", "), joined(pr, "flaky", ", "), joined(pr, "reviews", ", "), joined(pr, "sign_off", "; ")))
    parts.append("</table>")
    stats = repo.get("stats") or {}
    if stats:
        parts.append("<p>%s</p>" % "".join("<span class=pill>%s %s</span>" % (esc(k.replace("_", " ")), "-" if v is None else esc(v))
                                          for k, v in sorted(stats.items())))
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
            try:
                length = min(max(int(self.headers.get("Content-Length") or 0), 0), 4096)
            except ValueError:
                self.send_response(400)
                self.end_headers()
                return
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
            if url.path == "/status.json":
                data["cards"] = cards(data, token)
            body = json.dumps(data).encode() if url.path == "/status.json" else render_html(data, token).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json" if url.path == "/status.json" else "text/html; charset=utf-8")
            self.send_header("Set-Cookie", "kit_token=%s; HttpOnly; SameSite=Strict" % token)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                                        "connect-src 'self'; form-action 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)
    return Handler


def local_url(port: int, token: str) -> str:
    """The address that works in a browser on this machine, token included (also what url.txt holds)."""
    return "http://127.0.0.1:%d/?token=%s" % (port, token)


def port_in_use(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(2)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def local_get(url: str, timeout: float):
    """GET a 127.0.0.1 address directly: an http_proxy in the environment must never see the token or answer for us."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=timeout)


def is_dashboard(port: int) -> bool:
    """True when what answers on this port is a kit dashboard (it answers a request without the token with 403 `token needed`)."""
    try:
        local_get("http://127.0.0.1:%d/" % port, 3)
    except urllib.error.HTTPError as exc:
        return exc.code == 403 and exc.read(64) == b"token needed"
    except (OSError, ValueError):
        return False
    return False


def service_url_file() -> str:
    """Where the background dashboard (run by the gatekeeper user) keeps its bookmark."""
    gatekeeper = friendly.kit_users()["gatekeeper"]
    homes = friendly.homes_of(gatekeeper)
    home = next((h for h in homes if os.path.isdir(h)), homes[0])
    return os.path.join(home, ".config", "kit-dashboard", "url.txt")


def checked_url(text: str, port: int) -> Optional[str]:
    """The token in text as a local address, when the dashboard on this port accepts it."""
    found = re.search(r"token=([A-Za-z0-9_-]+)", text)
    if not found:
        return None
    url = local_url(port, found.group(1))
    try:
        local_get(url, 5).read(1)
    except (OSError, ValueError):
        return None
    return url


def usable_url(path: str, port: int) -> Optional[str]:
    """The bookmark in path as a local address, when this user may read it and the dashboard accepts its token."""
    try:
        with open(path, encoding="utf-8") as handle:
            return checked_url(handle.read(), port)
    except OSError:
        return None


def url_with_sudo(port: int) -> Optional[str]:
    """Read the background service's bookmark as the gatekeeper user; sudo may ask for this user's password."""
    gatekeeper, path = friendly.kit_users()["gatekeeper"], service_url_file()
    if not shutil.which("sudo"):
        return None
    print("The dashboard runs as %s. Reading its address with sudo (it may ask for your password)." % gatekeeper, file=sys.stderr, flush=True)
    proc = subprocess.run(["sudo", "-u", gatekeeper, "cat", path], stdout=subprocess.PIPE, text=True)
    return checked_url(proc.stdout, port) if proc.returncode == 0 else None


def find_url(port: int) -> Optional[str]:
    """The address with its token of the dashboard on this port: this user's bookmark, the service's, then sudo."""
    for path in (os.path.join(config_dir(), "url.txt"), service_url_file()):
        url = usable_url(path, port)
        if url:
            return url
    return url_with_sudo(port)


def show_url(url: str, opened: bool, already: bool = False) -> None:
    start = "The dashboard is already running. " if already else ""
    print(start + ("Opened it in your browser. Its address:" if opened else "Open it in a browser on this machine:"))
    print("  " + url, flush=True)


def open_running(port: int, opener: Callable[[str], bool] = webbrowser.open, print_url: bool = False) -> int:
    """`kit dashboard` when one already serves on this port: print its address and open it."""
    if not is_dashboard(port):
        raise errors.KitError("port %d is used by something that is not the kit dashboard. Pick another with --port <number>" % port)
    url = find_url(port)
    if not url and print_url:
        raise errors.KitError("could not read the dashboard's address. Run `sudo cat %s` to see it" % service_url_file())
    if print_url:
        print(url)
        return 0
    if url:
        show_url(url, opener(url), already=True)
        return 0
    gatekeeper = friendly.kit_users()["gatekeeper"]
    opener_cmd = "open" if sys.platform == "darwin" else "xdg-open"
    print("Dashboard is already running under %s. Open it with:\n  %s \"$(sudo cat %s)\"" % (gatekeeper, opener_cmd, service_url_file()))
    return 0


REMOTE_KIT_FALLBACK = "python3 /usr/local/lib/kit/kit.pyz"
URL_LINE = re.compile(r"https?://\S+token=[A-Za-z0-9_-]+")


def run_on_terminal(command: List[str]) -> Tuple[int, Optional[str]]:
    """Run an `ssh -t` command: everything it prints reaches this terminal (so a sudo prompt shows) except the
    dashboard address, which is kept. Returns (exit code, address or None)."""
    proc = subprocess.Popen(command, stdout=subprocess.PIPE)
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    pending, found = "", None
    while True:
        raw = os.read(proc.stdout.fileno(), 4096)
        if not raw:
            break
        chunk = decoder.decode(raw).replace("\r", "")
        pending += chunk
        *lines, pending = pending.split("\n")
        for line in lines:
            match = URL_LINE.search(line)
            if match:
                found = match.group(0)
            elif line:
                print(line, file=sys.stderr, flush=True)
        if pending and not ("http".startswith(pending) or pending.startswith("http")):
            sys.stderr.write(pending)
            sys.stderr.flush()
            pending = ""
    match = URL_LINE.search(pending)
    found = match.group(0) if match else found
    return proc.wait(), found


def remote_url(target: str, port: int, remote_kit: Optional[str]) -> str:
    """The remote dashboard's address with its token, from `kit dashboard --print-url` run there over ssh -t."""
    for kit_command in [remote_kit] if remote_kit else ["kit", REMOTE_KIT_FALLBACK]:
        code, url = run_on_terminal(["ssh", "-t", "--", target, "%s dashboard --print-url --port %d" % (kit_command, port)])
        if code == 0 and url:
            return url
        if code != 127 or remote_kit:
            break
    raise errors.KitError("could not get the dashboard address from %s. Check that `kit dashboard` works there, or name the kit "
                          "command with --remote-kit \"%s\"" % (target, REMOTE_KIT_FALLBACK))


def remote_text(target: str, command: str) -> Optional[str]:
    proc = subprocess.run(["ssh", "--", target, command], capture_output=True, text=True)
    return proc.stdout.replace("\r", "") if proc.returncode == 0 else None


def tunnel(target: str, local_port: int, remote_port: int, token: str) -> str:
    """A local address for the remote dashboard: reuses a tunnel already on local_port, else starts one in the background."""
    url = local_url(local_port, token)
    if is_dashboard(local_port):
        if checked_url(url, local_port):
            print("Reusing the tunnel already on port %d." % local_port, file=sys.stderr)
            return url
        raise errors.KitError("port %d serves another dashboard. Pick another with --local-port <number>" % local_port)
    if port_in_use(local_port):
        raise errors.KitError("port %d is taken (an old tunnel to a dashboard that stopped?). Stop it with "
                              "`pkill -f \"ssh -f -N .*-L %d:\"` or pick another --local-port" % (local_port, local_port))
    proc = subprocess.run(["ssh", "-f", "-N", "-o", "ExitOnForwardFailure=yes", "-L",
                           "%d:127.0.0.1:%d" % (local_port, remote_port), "--", target])
    for _ in range(50 if proc.returncode == 0 else 0):
        if checked_url(url, local_port):
            print("Started a tunnel to %s on port %d. Stop it with: pkill -f \"ssh -f -N .*-L %d:\"" % (target, local_port, local_port),
                  file=sys.stderr)
            return url
        time.sleep(0.1)
    raise errors.KitError("the ssh tunnel to %s on port %d did not start. Try `ssh %s` by hand" % (target, local_port, target))


def tailscale_url(target: str, port: int, token: str, name: Optional[str]) -> Tuple[str, Optional[str]]:
    """The tailnet https address of the remote dashboard, and a hint when `tailscale serve` does not forward its port."""
    if not name:
        status = remote_text(target, "tailscale status --json")
        try:
            name = json.loads(status or "")["Self"]["DNSName"].rstrip(".")
        except (ValueError, KeyError, TypeError):
            raise errors.KitError("could not read the tailnet name of %s. Pass it with --tailscale-host <name>" % target)
    serving = remote_text(target, "tailscale serve status --json") or ""
    hint = None
    if not re.search(r"(127\.0\.0\.1|localhost):%d\b" % port, serving):
        hint = "tailscale serve does not forward port %d on %s yet. On that machine run: tailscale serve --bg %d" % (port, target, port)
    return "https://%s/?token=%s" % (name, token), hint


def open_remote(target: str, port: int, local_port: int, remote_kit: Optional[str], via_tailscale: bool,
                tailscale_host: Optional[str], print_url: bool, opener: Callable[[str], bool] = webbrowser.open) -> int:
    """`kit dashboard --remote <ssh target>`: the dashboard of another machine, through an ssh tunnel or the tailnet."""
    found = remote_url(target, port, remote_kit)
    remote_port = urllib.parse.urlparse(found).port or port
    token = re.search(r"token=([A-Za-z0-9_-]+)", found).group(1)
    hint = None
    if via_tailscale:
        url, hint = tailscale_url(target, remote_port, token, tailscale_host)
    else:
        url = tunnel(target, local_port, remote_port, token)
    if hint:
        print(hint, file=sys.stderr)
    if print_url:
        print(url)
        return 1 if hint else 0
    show_url(url, False if hint else opener(url))
    return 1 if hint else 0


PIN_CHECK_SECONDS = 60
PIN_CHANGED_EXIT = 75


def hand_over_to_pinned(argv: List[str]) -> Optional[str]:
    """The background service starts in the kit main pins, so a new pin in kit.lock needs no install on the host. A
    pinned kit that fails its checksum is not run; the dashboard is read-only, so it serves with this kit and says so.
    Returns the pin's checksum this decision was made on, for the pin watcher to compare with (None: no pin)."""
    if not runner.running_pyz():
        return None
    try:
        host = hostmod.load()
        pinned = runner.pinned_for_host(host)
    except Exception as exc:
        print("dashboard: %s; serving with kit %s" % (exc, VERSION), file=sys.stderr, flush=True)
        return None
    if not pinned:
        return None
    try:
        judge = runner.judge_path(pinned[0], pinned[1], host.state_dir())
        if judge and not handed_over_just_now(host.state_dir(), pinned[0].get("checksum", "")):
            print("dashboard: kit %s hands over to %s, the kit main pins" % (VERSION, pinned[0].get("version", "?")), file=sys.stderr, flush=True)
            os.execve(sys.executable, [sys.executable, judge] + argv, dict(os.environ, **{runner.HANDED_OVER: "1"}))
    except (errors.KitError, OSError) as exc:
        print("dashboard: %s; serving with kit %s" % (exc, VERSION), file=sys.stderr, flush=True)
    return pinned[0].get("checksum")


HAND_OVER_RETRY_SECONDS = 120


def handed_over_just_now(state_dir: str, checksum: str) -> bool:
    """True when this service handed over to the same pinned kit moments ago and is starting again, so that kit exited
    soon after starting (a crash, or an option it does not know); the launcher then serves until the pin changes,
    instead of handing over in a loop. Otherwise records this hand-over and returns False."""
    record = os.path.join(state_dir, "dashboard-hand-over.json")
    try:
        with open(record) as handle:
            last = json.load(handle)
        if last.get("checksum") == checksum and 0 <= time.time() - float(last.get("at", 0)) < HAND_OVER_RETRY_SECONDS:
            print("dashboard: the kit main pins exited within %ds of the last hand-over; serving with kit %s until the pin "
                  "changes" % (HAND_OVER_RETRY_SECONDS, VERSION), file=sys.stderr, flush=True)
            return True
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    try:
        descriptor, temporary = tempfile.mkstemp(dir=state_dir, suffix=".tmp")
        with os.fdopen(descriptor, "w") as handle:
            json.dump({"checksum": checksum, "at": time.time()}, handle)
        os.replace(temporary, record)
    except OSError:
        pass
    return False


def current_pin() -> Dict[str, str]:
    """kit.lock's values for the pin the dashboard follows; empty when there is none it could run."""
    try:
        pinned = runner.pinned_for_host(hostmod.load())
    except (errors.KitError, OSError):
        return {}
    return pinned[0] if pinned else {}


def watch_pin(server: http.server.HTTPServer, every: float, changed: threading.Event, started: Optional[str] = None) -> None:
    """Stop serving when main pins another kit than the one pinned at start (and set changed): the service (launchd
    KeepAlive, systemd Restart=always) starts the launcher again, which hands over to the new pin. Comparing with the
    pin at start, not the running kit, keeps a dashboard whose hand-over failed from restarting every minute. started is
    the pin the hand-over decided on, so a pin that moves between the hand-over and here is still seen as a change."""
    if not runner.running_pyz():
        return
    if not started:
        try:
            started = current_pin().get("checksum") or runner.running_checksum()
        except Exception as exc:
            print("dashboard: pin check failed (%s); following the running kit" % exc, file=sys.stderr, flush=True)
            started = runner.running_checksum()

    def loop() -> None:
        while True:
            time.sleep(every)
            try:
                pin = current_pin()
            except Exception as exc:
                print("dashboard: pin check failed (%s); trying again in %ds" % (exc, every), file=sys.stderr, flush=True)
                continue
            if pin and pin["checksum"] != started:
                print("dashboard: main now pins %s; stopping so the service restarts in it" % pin.get("version", "?"),
                      file=sys.stderr, flush=True)
                changed.set()
                server.shutdown()
                return
    threading.Thread(target=loop, daemon=True).start()


def serve(port: int, bind: str = "127.0.0.1", on_ready: Optional[Callable[[str], None]] = None, watch: bool = False,
          pin_at_start: Optional[str] = None) -> bool:
    """Serve until stopped; True when it stopped because main pins another kit (with watch)."""
    try:  # bind first: a taken port must not rewrite the token or the bookmark of the dashboard already running
        server = http.server.ThreadingHTTPServer((bind, port), http.server.BaseHTTPRequestHandler)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            raise errors.KitError("port %d is already taken, probably by the dashboard that is already running. "
                                  "Run `kit dashboard` (no --serve) to open it, or pass another --port" % port)
        raise
    token = load_token(config_dir())
    server.RequestHandlerClass = make_handler(token)
    url = local_url(port, token)
    write_private(os.path.join(config_dir(), "url.txt"), url + "\n")
    print("dashboard on port %d; the bookmark with its token is in %s/url.txt" % (port, config_dir()), file=sys.stderr, flush=True)
    latest_health(15)
    if on_ready:
        on_ready(url)
    changed = threading.Event()
    if watch:
        watch_pin(server, float(os.environ.get("KIT_PIN_CHECK_SECONDS") or PIN_CHECK_SECONDS), changed, pin_at_start)
    server.serve_forever()
    return changed.is_set()
