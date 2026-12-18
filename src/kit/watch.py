"""The agent's side of the review loop.

`kit pr --watch` opens or updates the PR, then waits until the Runner posts the To fix list for this commit (after the
full check, the marks and the peer review) and prints it. Exit 0: nothing open for the agent; 3: items to fix or
answer; 2: still waiting when the time ran out; 4: the round limit stopped the loop and the Owner decides. While it
waits it keeps a heartbeat file, so the scheduled watcher knows this session is alive.

`kit watch --agent-command "<cmd>"` is for a schedule (cron or launchd) on the agent's machine. For each open PR the
Agent wrote whose To fix list is for the PR's current head and has items open for the agent, with no live
`kit pr --watch` and no session already started for that head, it starts the command once with the To fix list on
stdin. After the round limit the list shows nothing open, so nothing is started.
"""
import json
import os
import subprocess
import tempfile
import time
from typing import Callable, Dict, List, Optional

from kit import gitutil, tofix
from kit.settings import Settings

HEARTBEAT_STALE_S = 300


def state_dir(root: str) -> str:
    common = gitutil.out(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=root)
    folder = os.path.join(common, "kit-watch")
    os.makedirs(folder, exist_ok=True)
    return folder


def heartbeat_path(folder: str, number: int) -> str:
    return os.path.join(folder, "pr-%d.json" % number)


def beat(folder: str, number: int, head: str) -> None:
    with open(heartbeat_path(folder, number), "w") as handle:
        json.dump({"pid": os.getpid(), "head": head, "at": time.time()}, handle)


def alive(folder: str, number: int, now: Optional[float] = None) -> bool:
    try:
        with open(heartbeat_path(folder, number)) as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return False
    return (now or time.time()) - float(data.get("at", 0)) < HEARTBEAT_STALE_S


def gatekeeper_login(settings: Settings) -> str:
    return settings.role_login("gatekeeper", "app") or settings.role_login("gatekeeper")


def results_for(gh, repo: str, number: int, head: str, gatekeeper: str) -> Optional[str]:
    """The Gatekeeper's To fix comment for this head. Anyone can comment on a public repo, so a comment by anyone else
    never reaches the agent, and with no Gatekeeper login there is nothing to read."""
    if not gatekeeper:
        return None
    comment = gh.find_comment(repo, number, tofix.MARKER, gatekeeper)
    if comment and tofix.is_for_head(comment["body"], head):
        return comment["body"]
    return None


def wait(gh, repo: str, number: int, head: str, folder: str, timeout_s: float, interval_s: float,
         sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time, *, gatekeeper: str) -> Dict[str, object]:
    deadline = clock() + timeout_s
    try:
        while True:
            beat(folder, number, head)
            body = results_for(gh, repo, number, head, gatekeeper)
            if body is not None:
                return {"ready": True, "body": body, "open": tofix.open_count(body) or 0}
            if clock() >= deadline:
                return {"ready": False, "body": "", "open": 0}
            sleep(interval_s)
    finally:
        try:
            os.unlink(heartbeat_path(folder, number))
        except OSError:
            pass


def exit_code(result: Dict[str, object]) -> int:
    if not result["ready"]:
        return 2
    if tofix.STOPPED_LINE in str(result.get("body") or ""):
        return 4
    return 3 if result["open"] else 0


def started_path(folder: str, number: int, head: str) -> str:
    return os.path.join(folder, "started-%d-%s" % (number, head[:12]))


def sweep(gh, repo: str, folder: str, command: str, cwd: str, start: Optional[Callable[[str, str, str], None]] = None, *,
          gatekeeper: str) -> List[int]:
    """Start the agent command for every PR that needs a new session. Returns the PR numbers started."""
    start = start or start_detached
    started = []
    for pr in gh.list_open_prs(repo):
        if pr.get("author") != gh.login:
            continue
        number, head = pr["number"], pr["head_sha"]
        body = results_for(gh, repo, number, head, gatekeeper)
        if not body or not tofix.open_count(body) or alive(folder, number) or os.path.exists(started_path(folder, number, head)):
            continue
        start(command, body, cwd)
        open(started_path(folder, number, head), "w").close()
        started.append(number)
    return started


def start_detached(command: str, stdin_text: str, cwd: str) -> None:
    with tempfile.TemporaryFile(mode="w+") as handle:
        handle.write(stdin_text)
        handle.seek(0)
        subprocess.Popen(["/bin/sh", "-c", command], stdin=handle, cwd=cwd, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
