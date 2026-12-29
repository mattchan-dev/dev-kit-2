"""The agent's side of the review loop.

`kit pr --watch` opens or updates the PR, then waits until the Runner posts the To fix list for this commit (after the
full check, the marks and the peer review) and prints it. Exit 0: nothing open for the agent; 3: items to fix or
answer; 2: still waiting when the time ran out; 4: the round limit stopped the loop and the Owner decides. While it
waits it keeps a heartbeat file and a claim comment on the PR, so the scheduled watcher, here or on another host,
knows this session is on it.

`kit watch` is for a schedule on the agent's machine (`kit watch install` sets one up). For each open PR the Agent
wrote whose To fix list is for the PR's current head and has items open for the agent, it starts one agent session
when that set of open items is new: a new head, or a new Owner comment on the same head. The same open items never
start a second session. It skips a PR with a live session here, a live `kit pr --watch`, or a fresh claim from another
host, and starts at most `--max-sessions` at once. After the round limit the list shows nothing open, so nothing is
started.

Each session runs through `kit watch session` in a worktree of the PR's branch (never the main clone), with the PR's
number, branch, head and repo in KIT_PR, KIT_PR_BRANCH, KIT_PR_HEAD and KIT_REPO and the To fix list on stdin. It posts
a claim comment when it starts and when it ends, is stopped after `--limit-minutes`, and writes one log file per run
under the clone's kit-watch folder (kept 14 days).
"""
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from kit import errors, gitutil, tofix
from kit.settings import Settings

HEARTBEAT_STALE_S = 300
CLAIM_MARKER = "<!-- kit:agent-claim -->"
DEFAULT_LIMIT_S = 3600
DEFAULT_MAX_SESSIONS = 2
LOG_KEEP_S = 14 * 86400
STOP_GRACE_S = 10
CLAUDE_TOOLS = ["Read", "Edit", "Write", "Glob", "Grep", "Bash(git:*)", "Bash(kit:*)", "Bash(python3:*)", "Bash(python3.9:*)",
                "Bash(cd:*)", "Bash(ls:*)", "Bash(cat:*)", "Bash(grep:*)", "Bash(head:*)", "Bash(tail:*)", "Bash(wc:*)"]
AGENT_PROMPT = (
    "You were started by `kit watch` because a PR you wrote has new items on its To fix list. The PR, its branch and "
    "the list are below; this folder is a worktree of that branch. Read AGENTS.md first and follow it. You want this PR "
    "to merge, so settle every item. For a question give the fact and supporting evidence for this revision, "
    "or explain what is unknown. For evidence alone, send one kit answer and stop without a commit or push. "
    "A BLOCKER must be fixed, or answered with `kit answer <id> \"defer: <reason>\"` (it "
    "files a backlog item) or `kit answer <id> \"won't fix: <reason>\"` with a reason the reviewer will accept; until the "
    "reviewer accepts it or the Owner ticks it, it still blocks the merge. A rejected answer means fix it or give a "
    "better reason. Fix a SHOULD-FIX by default, or defer or decline it with a reason. Fix each NOTE in this PR too "
    "and answer it `fixed in <sha>`, or decline it with `won't fix: <reason>`: nothing files a note after the merge. File only a NOTE that belongs outside this PR with `kit backlog add \"<the note>\"`, "
    "commit it, and answer it `logged: <path>`. A NOTE the list marks not owed needs nothing. Fix the Owner's items. Give all your answers in one `kit answer <id> \"<answer>\" <id> \"<answer>\" ...` call, which posts one comment. Then run `kit check` and push with `kit pr --summary \"<one line>\"`. Do not run `kit pr --watch`: "
    "when the Runner posts new results, a new session starts. If the outcome changed, update the ELI10 section with `--description` in plain language "
    "and keep implementation notes in `--technical-details`. Stop when every open item is fixed or answered.")


def state_dir(root: str) -> str:
    common = gitutil.out(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=root)
    folder = os.path.join(common, "kit-watch")
    os.makedirs(folder, exist_ok=True)
    return folder


def host_name() -> str:
    return os.environ.get("KIT_WATCH_HOST") or socket.gethostname().split(".")[0]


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
        if "\n" + tofix.QUESTION_LINE in comment["body"] and tofix.open_count(comment["body"]) == 0:
            return None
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


def wake_key(head: str, ids: List[str]) -> str:
    """One key per head and set of open items: a new Owner comment on the same head gives a new key."""
    return hashlib.sha1(("%s\0%s" % (head, ",".join(sorted(ids)))).encode()).hexdigest()[:12]


def started_path(folder: str, number: int, key: str) -> str:
    return os.path.join(folder, "started-%d-%s" % (number, key))


def session_path(folder: str, number: int) -> str:
    return os.path.join(folder, "session-%d.json" % number)


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def read_json(path: str) -> Dict[str, Any]:
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def session_alive(folder: str, number: int, limit_s: float, now: Optional[float] = None) -> bool:
    data = read_json(session_path(folder, number))
    if not data.get("pid"):
        return False
    if (now or time.time()) - float(data.get("started", 0)) > limit_s + 2 * STOP_GRACE_S + 60:
        return False
    return pid_alive(int(data["pid"]))


def live_sessions(folder: str, limit_s: float) -> List[int]:
    numbers = []
    for name in os.listdir(folder):
        if name.startswith("session-") and name.endswith(".json"):
            try:
                number = int(name[len("session-"):-len(".json")])
            except ValueError:
                continue
            if session_alive(folder, number, limit_s):
                numbers.append(number)
    return sorted(numbers)


def claim_text(state: str, host: str, head: str, ids: List[str], note: str = "", at: Optional[float] = None) -> str:
    at = at or time.time()
    when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(at))
    items = ", ".join(item_label(i) for i in ids) or "none"
    headline = {"working": "Agent working on this PR", "done": "Agent session finished",
                "stopped": "Agent session stopped"}.get(state, "Agent session")
    lines = [CLAIM_MARKER, "%s: host %s, head `%s`, %s." % (headline, host, head[:10], when), "", "Open items it took: %s" % items]
    if note:
        lines += ["", note]
    lines += ["", "<!-- claim state=%s host=%s at=%d -->" % (state, host_token(host), int(at))]
    return "\n".join(lines) + "\n"


def item_label(item: str) -> str:
    """One open id as people read it: the wake key's `:rejected` suffix becomes words."""
    plain_id, _, why = item.partition(":")
    return "`%s`%s" % (plain_id, " (answer rejected)" if why.startswith("rejected") else "")


def host_token(host: str) -> str:
    """The host name as the claim marker keeps it: one word, so a name with spaces or `=` still reads back."""
    return re.sub(r"[^A-Za-z0-9._-]", "-", host or "") or "-"


def parse_claim(body: str) -> Dict[str, str]:
    for line in (body or "").splitlines():
        line = line.strip()
        if line.startswith("<!-- claim ") and line.endswith("-->"):
            return dict(part.split("=", 1) for part in line[len("<!-- claim "):-3].split() if "=" in part)
    return {}


def claimed_elsewhere(gh, repo: str, number: int, me: str, limit_s: float, now: Optional[float] = None) -> str:
    """The other host whose agent session claimed this PR within the time limit, or ""."""
    comment = gh.find_comment(repo, number, CLAIM_MARKER, gh.login) if hasattr(gh, "find_comment") else None
    claim = parse_claim(comment["body"]) if comment else {}
    if claim.get("state") != "working" or claim.get("host") in ("", None, host_token(me)):
        return ""
    try:
        at = float(claim.get("at", "0"))
    except ValueError:
        return ""
    return claim["host"] if (now or time.time()) - at < limit_s else ""


def post_claim(gh, repo: str, number: int, text: str) -> str:
    """Post or update the claim. A failure is returned, never raised: the claim must not stop the work."""
    try:
        gh.upsert_comment(repo, number, CLAIM_MARKER, text)
        return ""
    except Exception as exc:
        return "could not post the claim comment: %s" % exc


def sweep(gh, repo: str, folder: str, command: str, cwd: str, start: Optional[Callable[[Dict[str, Any]], Optional[int]]] = None, *,
          gatekeeper: str, me: str = "", limit_s: float = DEFAULT_LIMIT_S, max_sessions: int = DEFAULT_MAX_SESSIONS,
          problems: Optional[List[str]] = None) -> List[int]:
    """Start the agent command for every PR that needs a new session. Returns the PR numbers started. A PR whose
    session cannot start is listed in problems and tried again on the next sweep; the other PRs still get theirs."""
    start = start or start_session
    problems = problems if problems is not None else []
    me = me or host_name()
    started = []
    live = live_sessions(folder, limit_s)
    for pr in gh.list_open_prs(repo):
        if pr.get("author") != gh.login:
            continue
        number, head = pr["number"], pr["head_sha"]
        body = results_for(gh, repo, number, head, gatekeeper)
        if not body or not tofix.open_count(body):
            continue
        ids = tofix.open_ids(body)
        key = wake_key(head, tofix.open_ids(body, whole_question_batch=True))
        if os.path.exists(started_path(folder, number, key)) or alive(folder, number) or number in live:
            continue
        if claimed_elsewhere(gh, repo, number, me, limit_s):
            continue
        if len(live) >= max_sessions:
            break
        job = {"number": number, "head": head, "branch": pr.get("head_ref", ""), "repo": repo, "key": key, "ids": ids,
               "body": body, "command": command, "cwd": cwd, "folder": folder, "limit_s": limit_s, "host": me}
        try:
            pid = start(job)
        except Exception as exc:
            problems.append("PR #%d: %s" % (number, exc))
            continue
        open(started_path(folder, number, key), "w").close()
        with open(session_path(folder, number), "w") as handle:
            json.dump({"pid": pid or 0, "key": key, "head": head, "started": time.time()}, handle)
        if pid:
            live.append(number)
        started.append(number)
    with open(os.path.join(folder, "last-sweep.json"), "w") as handle:
        json.dump({"at": time.time(), "host": me, "started": started, "live": live, "problems": problems}, handle)
    prune(folder)
    return started


def prune(folder: str, now: Optional[float] = None) -> None:
    now = now or time.time()
    logs = os.path.join(folder, "logs")
    for base, prefix, keep in ((logs, "", LOG_KEEP_S), (folder, "started-", 2 * LOG_KEEP_S)):
        if not os.path.isdir(base):
            continue
        for name in os.listdir(base):
            path = os.path.join(base, name)
            if name.startswith(prefix) and os.path.isfile(path) and now - os.path.getmtime(path) > keep:
                os.unlink(path)


def worktree_for(root: str, branch: str) -> str:
    """A worktree of the PR's branch, made or fast-forwarded to what is pushed. Never the main clone."""
    if not branch:
        raise OSError("the PR names no branch")
    gitutil.run(["fetch", "-q", "origin", branch], cwd=root, check=False)
    remote = "refs/remotes/origin/%s" % branch
    main = os.path.realpath(gitutil.out(["rev-parse", "--show-toplevel"], cwd=root))
    listing = gitutil.out(["worktree", "list", "--porcelain"], cwd=root)
    path = ""
    for block in listing.split("\n\n"):
        fields = dict(line.split(" ", 1) for line in block.splitlines() if " " in line)
        if fields.get("branch") == "refs/heads/" + branch:
            path = fields.get("worktree", "")
    if path and os.path.realpath(path) == main:
        raise OSError("branch %s is checked out in the main clone; switch the main clone to another branch" % branch)
    if not path:
        path = os.path.join(os.path.dirname(main), "%s-pr-%s" % (os.path.basename(main), branch.replace("/", "-")))
        if gitutil.rev("refs/heads/" + branch, cwd=root):
            gitutil.run(["worktree", "add", "-q", path, branch], cwd=root)
        else:
            gitutil.run(["worktree", "add", "-q", "--track", "-b", branch, path, remote], cwd=root)
    merged = gitutil.run(["merge", "-q", "--ff-only", remote], cwd=path, check=False)
    if merged.returncode != 0:
        raise OSError("the worktree %s has diverged from the pushed branch %s (an unpushed commit?): %s"
                      % (path, branch, (merged.stderr or merged.stdout or "").strip()[:200]))
    return path


def kit_words() -> List[str]:
    from kit import runner
    running = runner.running_pyz()
    if running:
        return [sys.executable, running]
    package = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return [sys.executable, "-c", "import sys; sys.path.insert(0, %r); from kit import cli; sys.exit(cli.main(sys.argv[1:]))" % package]


def start_session(job: Dict[str, Any]) -> int:
    """Make the worktree, then start `kit watch session` detached. Returns its process id."""
    folder = job["folder"]
    worktree = worktree_for(job["cwd"], job["branch"])
    os.makedirs(os.path.join(folder, "logs"), exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    log = os.path.join(folder, "logs", "pr-%d-%s.log" % (job["number"], stamp))
    body_file = os.path.join(folder, "logs", "pr-%d-%s.to-fix.md" % (job["number"], stamp))
    with open(body_file, "w") as handle:
        handle.write(job["body"])
    argv = kit_words() + ["watch", "session", "--pr", str(job["number"]), "--head", job["head"], "--branch", job["branch"],
                          "--repo", job["repo"], "--worktree", worktree, "--input", body_file, "--log", log,
                          "--limit-minutes", str(job["limit_s"] / 60.0), "--host", job["host"],
                          "--items", ",".join(job["ids"]), "--command", job["command"]]
    proc = subprocess.Popen(argv, cwd=worktree, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    return proc.pid


def session_input(number: int, branch: str, head: str, repo: str, body: str) -> str:
    return "PR #%d in %s, branch %s, head %s\n\n%s" % (number, repo, branch, head, body)


def run_session(gh, *, number: int, head: str, branch: str, repo: str, worktree: str, input_path: str, log: str,
                limit_s: float, host: str, ids: List[str], command: str, folder: str,
                clock: Callable[[], float] = time.time) -> int:
    """Run one agent session: claim the PR, run the command with a time limit, then say how it ended."""
    with open(session_path(folder, number), "w") as handle:
        json.dump({"pid": os.getpid(), "key": wake_key(head, ids), "head": head, "started": clock(), "log": log}, handle)
    with open(input_path) as handle:
        body = handle.read()
    problem = post_claim(gh, repo, number, claim_text("working", host, head, ids))
    env = dict(os.environ, KIT_PR=str(number), KIT_PR_BRANCH=branch, KIT_PR_HEAD=head, KIT_REPO=repo, KIT_TO_FIX_FILE=input_path)
    began = clock()
    with open(log, "a") as out:
        out.write("== kit watch session: PR #%d head %s on %s, in %s\n" % (number, head[:10], host, worktree))
        if problem:
            out.write("== %s\n" % problem)
        out.flush()
        proc = subprocess.Popen(["/bin/sh", "-c", command], cwd=worktree, stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT,
                                env=env, start_new_session=True, text=True)
        try:
            proc.stdin.write(session_input(number, branch, head, repo, body))
            proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            code = proc.wait(timeout=limit_s)
            state, note = "done", "Exit %d after %d min. `kit watch status` on %s shows the log." % (code, (clock() - began) // 60, host)
        except subprocess.TimeoutExpired:
            stop(proc)
            code = 124
            state, note = "stopped", "Stopped at the %d minute limit. `kit watch status` on %s shows the log." % (limit_s // 60, host)
        out.write("== %s Log: %s\n" % (note, log))
    post_claim(gh, repo, number, claim_text(state, host, head, ids, note))
    try:
        os.unlink(session_path(folder, number))
    except OSError:
        pass
    return code


def stop(proc: subprocess.Popen) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except OSError:
            return
        try:
            proc.wait(timeout=STOP_GRACE_S)
            return
        except subprocess.TimeoutExpired:
            continue


def claude_command(allow: Optional[List[str]] = None) -> str:
    tools = ",".join(CLAUDE_TOOLS + list(allow or []))
    return "claude -p %s --permission-mode acceptEdits --allowedTools %s" % (shlex.quote(AGENT_PROMPT), shlex.quote(tools))


def codex_argv(root: str) -> List[str]:
    common_dir = gitutil.out(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=root)
    worktree_git_dir = gitutil.out(["rev-parse", "--absolute-git-dir"], cwd=root)
    if common_dir == worktree_git_dir:
        raise errors.KitError("Codex PR follow-up must run in a linked worktree")
    git_permissions = {
        common_dir: "read",
        **{os.path.join(common_dir, directory): "write" for directory in ("objects", "refs", "logs")},
        worktree_git_dir: "write",
        os.path.join(worktree_git_dir, "config.worktree"): "read",
    }
    filesystem = "{%s}" % ", ".join(
        "%s=%s" % (json.dumps(path), json.dumps(access)) for path, access in git_permissions.items()
    )
    return [
        "codex", "exec", "--ignore-user-config", "--web-search", "disabled", "--enable", "network_proxy",
        "--config", "approval_policy=never", "--config", "default_permissions=kit-watch",
        "--config", 'permissions.kit-watch.extends=":workspace"',
        "--config", "permissions.kit-watch.filesystem=" + filesystem,
        "--config", 'permissions.kit-watch.network={enabled=true,domains={"github.com"="allow","api.github.com"="allow"}}',
        "-",
    ]


def schedule(system: str, home: str, clone: str, watch_argv: List[str], every_s: int = 120) -> Dict[str, Any]:
    """The files and commands that run `kit watch` every few minutes as this user: a systemd user timer on Linux and
    WSL, a launchd agent on macOS. The job runs in a login shell, so the agent token and PATH from the profile apply."""
    line = "cd %s && %s" % (shlex.quote(clone), " ".join(shlex.quote(w) for w in watch_argv))
    if system == "macos":
        plist = os.path.join(home, "Library", "LaunchAgents", "dev.kit.watch.plist")
        logs = os.path.join(home, "Library", "Logs", "kit-watch.log")
        script = "source ~/.zshrc >/dev/null 2>&1; " + line
        text = ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>\n'
                "<key>Label</key><string>dev.kit.watch</string>\n"
                "<key>ProgramArguments</key><array><string>/bin/zsh</string><string>-lc</string><string>%s</string></array>\n"
                "<key>StartInterval</key><integer>%d</integer>\n<key>RunAtLoad</key><true/>\n"
                "<key>StandardOutPath</key><string>%s</string>\n<key>StandardErrorPath</key><string>%s</string>\n"
                "</dict></plist>\n" % (xml_escape(script), every_s, xml_escape(logs), xml_escape(logs)))
        domain = "gui/%d" % os.getuid()
        return {"files": {plist: text}, "optional": [["launchctl", "bootout", domain, plist]],
                "install": [["launchctl", "bootout", domain, plist], ["launchctl", "bootstrap", domain, plist]],
                "uninstall": [["launchctl", "bootout", domain, plist]], "hints": ["The Mac runs it only while it is awake."]}
    units = os.path.join(home, ".config", "systemd", "user")
    service = ("[Unit]\nDescription=kit watch: start an agent session for PRs whose To fix list waits on the agent\n\n"
               "[Service]\nType=oneshot\nExecStart=/bin/bash -lc %s\n" % systemd_quote(line))
    timer = ("[Unit]\nDescription=kit watch every %d s\n\n[Timer]\nOnBootSec=90s\nOnUnitActiveSec=%ds\n\n"
             "[Install]\nWantedBy=timers.target\n" % (every_s, every_s))
    user = os.environ.get("USER") or "this user"
    return {"files": {os.path.join(units, "kit-watch.service"): service, os.path.join(units, "kit-watch.timer"): timer},
            "install": [["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "--now", "kit-watch.timer"]],
            "uninstall": [["systemctl", "--user", "disable", "--now", "kit-watch.timer"]],
            "hints": ["So the timer runs with nobody logged in, an admin runs once: sudo loginctl enable-linger %s" % user]}


def xml_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def systemd_quote(text: str) -> str:
    return '"%s"' % text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")


def status(folder: str, limit_s: float = DEFAULT_LIMIT_S, now: Optional[float] = None) -> List[str]:
    now = now or time.time()
    last = read_json(os.path.join(folder, "last-sweep.json"))
    lines = ["last sweep: %s" % ("%d s ago on %s, started %s" % (now - last["at"], last.get("host", "?"),
                                                                  ", ".join("#%d" % n for n in last.get("started") or []) or "nothing")
                                 if last.get("at") else "never")]
    lines += ["could not start: %s" % p for p in last.get("problems") or []]
    live = live_sessions(folder, limit_s)
    lines.append("live sessions: %s" % (", ".join("#%d" % n for n in live) or "none"))
    logs = os.path.join(folder, "logs")
    recent = sorted((n for n in os.listdir(logs) if n.endswith(".log")), reverse=True)[:5] if os.path.isdir(logs) else []
    lines += ["log: %s" % os.path.join(logs, n) for n in recent]
    return lines


def run_quiet(argv: List[str], env: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, env=dict(os.environ, **(env or {})))
    except OSError as exc:
        return 127, str(exc)
    return proc.returncode, (proc.stderr or proc.stdout).strip()


def user_bus_env(user: str, uid: int, probe: Callable[[List[str]], Tuple[int, str]] = run_quiet,
                 exists: Callable[[str], bool] = os.path.exists, sleep: Callable[[float], None] = time.sleep,
                 runtime: str = "") -> Dict[str, str]:
    """What `systemctl --user` needs to reach this user's systemd: its runtime folder and bus. Under `sudo -iu` neither is
    set and, without linger, there is no user systemd at all. Turns linger on when this user may (loginctl allows it for
    oneself on most systems), waits for the bus, and otherwise stops with the one command an admin runs."""
    runtime = runtime or os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % uid
    bus = os.path.join(runtime, "bus")
    if not exists(bus):
        code, out = probe(["loginctl", "show-user", user, "--property=Linger", "--value"])
        if code != 0 or out.strip() != "yes":
            probe(["loginctl", "enable-linger", user])
        for _ in range(20):
            if exists(bus):
                break
            sleep(0.5)
    if not exists(bus):
        raise errors.KitError("systemd has no user session for %s, so its timer cannot be installed (no %s). An admin runs "
                              "once: sudo loginctl enable-linger %s ; then run `kit watch install` again as %s. On WSL2, "
                              "systemd must be on too ([boot] systemd=true in /etc/wsl.conf)." % (user, bus, user, user))
    return {"XDG_RUNTIME_DIR": runtime, "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + bus}


def apply(plan: Dict[str, Any], action: str, run: Callable[[List[str]], int] = None, env: Optional[Dict[str, str]] = None) -> List[str]:
    """Write the schedule's files (install) or remove them (uninstall) and run its commands. Returns what it did. A
    command that fails stops the install with its error (only the ones the plan lists as optional may fail: unloading a
    job that is not loaded)."""
    def default_run(argv: List[str]) -> int:
        code, out = run_quiet(argv, env)
        if code and out:
            errors_seen.append(out)
        return code
    errors_seen: List[str] = []
    run = run or default_run
    optional = plan.get("optional") or []
    done = []
    if action == "install":
        for path, text in plan["files"].items():
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as handle:
                handle.write(text)
            done.append("wrote %s" % path)
    for argv in plan[action]:
        code = run(argv)
        if code != 0 and action == "install" and argv not in optional:
            raise errors.KitError("%s failed (exit %d)%s; the schedule is not running" % (
                " ".join(argv), code, ": " + errors_seen[-1] if errors_seen else ""))
        done.append("ran %s%s" % (" ".join(argv), "" if code == 0 else " (exit %d)" % code))
    if action == "uninstall":
        for path in plan["files"]:
            if os.path.exists(path):
                os.unlink(path)
                done.append("removed %s" % path)
    return done


def system_name() -> str:
    return "macos" if sys.platform == "darwin" else "linux"


def which_kit() -> List[str]:
    found = shutil.which("kit")
    return [found] if found else kit_words()
