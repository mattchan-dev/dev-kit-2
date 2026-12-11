"""Peer review by a fresh session (release 3).

kit-settings rows (reviewers are data: a new tool is a new row):
    reviewer  claude  run="claude -p --output-format json"  session=json:session_id  version="claude --version"  min-version=2.0  trusted=yes
    reviewer  codex   run="codex exec --json -"            session=regex:"thread_id\\":\\s*\\"([^\\"]+)"  trusted=no

The Gatekeeper starts the tool as the reviewer OS user, which holds the tools' logins and never runs PR code. The
tool reads the prompt on stdin, runs in a folder holding the review packet (the diff, the hard rules, PREFLIGHT.md and
the evidence), and its session id is read from its output: `json:<field>` (dots for nesting; the last JSON object in
the output) or `regex:<pattern>` (group 1). Its review must have two parts, "## Implementation review" and
"## Design review", and end with `VERDICT: approve` or `VERDICT: changes`. It may accept a skipped habit with
`ACCEPT-SKIP: <habit>`.

A review counts only when its tool row is trusted (the Owner set trusted=yes and `kit peer-review --test <tool>`
passed on this host for the tool's current version) and its session is not the author's (`session:` line in the PR
body). A PR whose author session is unknown gets an advisory review only. Owner-only-file changes need two counting
approvals from different tools (a second model).
"""
import json
import os
import re
import shlex
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from kit import errors, preflight, secretguard
from kit.settings import Row, Settings

MARKER = "<!-- kit:review -->"
SESSION_LINE = re.compile(r"^session:\s*(?P<tool>[A-Za-z0-9._-]+):(?P<id>\S+)\s*$", re.M)
VERDICT = re.compile(r"^\s*VERDICT:\s*(approve|changes)\s*$", re.I | re.M)
ACCEPT = re.compile(r"^\s*ACCEPT-SKIP:\s*(.+?)\s*$", re.M)
TEST_PROMPT = "This is a connection test from dev-kit. Reply with the single word OK."


def reviewers(settings: Settings) -> List[Row]:
    return settings.of("reviewer")


def author_session(body: str) -> Optional[Tuple[str, str]]:
    match = SESSION_LINE.search(body or "")
    return (match.group("tool").lower(), match.group("id")) if match else None


def session_from(output: str, spec: str) -> str:
    kind, _, where = spec.partition(":")
    if kind == "json":
        for line in reversed([l for l in output.strip().splitlines() if l.strip().startswith("{")] or [output]):
            try:
                value: Any = json.loads(line)
            except ValueError:
                continue
            for part in where.split("."):
                value = value.get(part) if isinstance(value, dict) else None
            if value:
                return str(value)
        return ""
    if kind == "regex":
        match = re.search(where, output)
        return match.group(1) if match else ""
    raise errors.KitError("reviewer session=%s: use json:<field> or regex:<pattern>" % spec)


TEXT_FIELDS = ("result", "response", "message", "text", "item.text")


def review_text(output: str) -> str:
    """The review itself: the last JSON line with a text field (`result` for claude -p, `item.text` for codex exec
    --json), else the raw output."""
    for line in reversed(output.strip().splitlines()):
        if line.strip().startswith("{"):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            for key in TEXT_FIELDS:
                value: Any = data
                for part in key.split("."):
                    value = value.get(part) if isinstance(value, dict) else None
                if isinstance(value, str) and value.strip():
                    return value
    return output


def version_ok(found: str, minimum: str) -> bool:
    if not minimum:
        return True
    nums = lambda text: [int(n) for n in re.findall(r"\d+", text)[:3]]
    have = nums(found)
    return bool(have) and have >= nums(minimum)


def prompt(pr: Dict[str, Any]) -> str:
    return ("You are reviewing a pull request as a fresh session; you did not write it. The folder you are in holds "
            "diff.patch (the change), rules.md (the project's hard rules and preflight habits), evidence.md (what the "
            "proofs showed) and pr.md (the PR's own description).\n\n"
            "Write two parts.\n## Implementation review\nIs this change correct and clean? Do the new tests only repeat "
            "the code back?\n## Design review\nStep back: is this the right approach? Does the README, including its "
            "diagram, still describe the project and match the code, and does the diagram read easily? For a tiny change "
            "this part may be one line, \"no design impact\"; you decide that, not the author.\n\n"
            "For each habit the PR marks skipped, if the reason holds, add a line `ACCEPT-SKIP: <habit name>`.\n"
            "End with exactly one line: `VERDICT: approve` or `VERDICT: changes`.\n\nPR #%d: %s\n" % (pr["number"], pr["title"]))


def write_packet(folder: str, diff: str, rules_text: str, evidence: str, pr_body: str) -> None:
    for name, text in (("diff.patch", diff), ("rules.md", rules_text), ("evidence.md", evidence),
                       ("pr.md", SESSION_LINE.sub("session: (hidden from the reviewer)", pr_body or ""))):
        path = os.path.join(folder, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(secretguard.scrub(text))
        os.chmod(path, 0o644)


def parse(output: str) -> Dict[str, Any]:
    text = review_text(output)
    verdicts = VERDICT.findall(text)
    has_parts = "## implementation review" in text.lower() and "## design review" in text.lower()
    verdict = verdicts[-1].lower() if verdicts and has_parts else ""
    return {"verdict": verdict, "accepted_skips": [preflight.norm(a) for a in ACCEPT.findall(text)],
            "text": secretguard.scrub(text.strip())[:6000],
            "problem": "" if verdict else ("the review lacks the two parts" if not has_parts else "no VERDICT line")}


# run(shell_line, stdin_text, cwd) -> (code, output)
ToolRunner = Callable[[str, str, str], Tuple[int, str]]


def run_review(row: Row, pr: Dict[str, Any], packet: str, run: ToolRunner, tested: Dict[str, Any]) -> Dict[str, Any]:
    code, output = run(row.opts.get("run", ""), prompt(pr), packet)
    result = parse(output)
    sid = session_from(output, row.opts.get("session", "json:session_id"))
    result.update(tool=row.name, session=sid, exit=code, at=time.time(), head=pr["head_sha"])
    if code != 0:
        result.update(verdict="", problem="the tool exited with %d" % code)
    if not sid:
        result.update(verdict="", problem="no session id in the tool's output (session=%s)" % row.opts.get("session"))
    author = author_session(pr.get("body") or "")
    trusted, why = is_trusted(row, tested)
    if author is None:
        result.update(counts=False, why="advisory: the PR has no `session:` line, so a fresh session cannot be proved")
    elif sid and author == (row.name.lower(), sid):
        result.update(counts=False, verdict="rejected", why="rejected: this is the author's own session (%s:%s)" % author)
    elif not trusted:
        result.update(counts=False, why="advisory: %s" % why)
    else:
        result.update(counts=bool(result["verdict"]), why="counts: trusted tool, fresh session" if result["verdict"] else result["problem"])
    return result


def is_trusted(row: Row, tested: Dict[str, Any]) -> Tuple[bool, str]:
    if row.opts.get("trusted") != "yes":
        return False, "the Owner has not set trusted=yes for %s" % row.name
    record = tested.get(row.name)
    if not record or not record.get("ok"):
        return False, "`kit peer-review --test %s` has not passed on this host" % row.name
    return True, ""


def test_tool(row: Row, run: ToolRunner, folder: str) -> Dict[str, Any]:
    """`kit peer-review --test`: the tool answers, its session id is readable, and its version is new enough."""
    version = ""
    if row.opts.get("version"):
        _, version = run(row.opts["version"], "", folder)
        version = version.strip().splitlines()[0] if version.strip() else ""
    code, output = run(row.opts.get("run", ""), TEST_PROMPT, folder)
    sid = session_from(output, row.opts.get("session", "json:session_id")) if code == 0 else ""
    problems = []
    if code != 0:
        problems.append("the tool exited with %d" % code)
    if code == 0 and not sid:
        problems.append("no session id at %s in its output" % row.opts.get("session", "json:session_id"))
    if not version_ok(version, row.opts.get("min-version", "")):
        problems.append("version %r is older than min-version %s" % (version, row.opts.get("min-version")))
    return {"ok": not problems, "problems": problems, "version": version, "session": sid, "at": time.time()}


def counting(reviews: List[Dict[str, Any]], head: str) -> List[Dict[str, Any]]:
    return [r for r in reviews if r.get("counts") and r.get("head") == head and r.get("verdict") == "approve"]


def merge_problem(reviews: List[Dict[str, Any]], head: str, settings: Settings, owner_files: List[str]) -> str:
    """Why the reviews do not yet allow a merge, or "" when they do. Without a trusted=yes row reviews are advice only."""
    if not [row for row in reviewers(settings) if row.opts.get("trusted") == "yes"]:
        return ""
    good = counting(reviews, head)
    if any(r.get("counts") and r.get("head") == head and r.get("verdict") == "changes" for r in reviews):
        return "a trusted reviewer asked for changes"
    if not good:
        return "no approving review from a trusted reviewer in a fresh session yet"
    if owner_files and len({r["tool"] for r in good}) < 2:
        return "owner-only files changed: a second model (another trusted tool) must also approve"
    return ""


def accepted_skips(reviews: List[Dict[str, Any]], head: str) -> List[str]:
    found: List[str] = []
    for review in reviews:
        if review.get("counts") and review.get("head") == head:
            found += review.get("accepted_skips", [])
    return found


def render(reviews: List[Dict[str, Any]], head: str) -> str:
    lines = [MARKER, "### Peer review", ""]
    current = [r for r in reviews if r.get("head") == head]
    if not current:
        lines.append("No review of this head yet.")
    for r in current:
        lines.append("**%s** (session `%s`): %s. %s" % (r["tool"], r.get("session") or "?", r.get("verdict") or "no verdict", r.get("why", "")))
        if r.get("accepted_skips"):
            lines.append("Accepted skips: %s" % ", ".join(r["accepted_skips"]))
        lines += ["", "<details><summary>Review</summary>", "", r.get("text", ""), "", "</details>", ""]
    return secretguard.scrub("\n".join(lines)) + "\n"


def shell_runner(command_for: Callable[[str], List[str]], env: Dict[str, str]) -> ToolRunner:
    def run(line: str, stdin_text: str, cwd: str) -> Tuple[int, str]:
        proc = subprocess.run(command_for("cd %s && %s" % (shlex.quote(cwd), line)), input=stdin_text, capture_output=True,
                              text=True, env=env, timeout=1800)
        return proc.returncode, proc.stdout + ("\n" + proc.stderr if proc.returncode else "")
    return run


def tested_path(state_dir: str) -> str:
    return os.path.join(state_dir, "reviewers.json")


def load_tested(state_dir: str) -> Dict[str, Any]:
    try:
        with open(tested_path(state_dir)) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def save_tested(state_dir: str, name: str, result: Dict[str, Any]) -> None:
    data = load_tested(state_dir)
    data[name] = result
    os.makedirs(state_dir, exist_ok=True)
    tmp = tested_path(state_dir) + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(data, handle, indent=1, sort_keys=True)
    os.replace(tmp, tested_path(state_dir))


def host_runner(reviewer_user: Optional[str]) -> ToolRunner:
    """Start tools as the reviewer user (its own HOME, where the tools' logins live). None: this user (tests only)."""
    if not reviewer_user:
        return shell_runner(lambda line: ["/bin/sh", "-c", line], dict(os.environ))
    safe = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    return shell_runner(lambda line: ["sudo", "-n", "-u", reviewer_user, "-H", "--", "env", "PATH=" + safe, "LANG=C.UTF-8",
                                      "KIT_ROLE=reviewer", "/bin/sh", "-c", line], {"PATH": safe, "LANG": "C.UTF-8"})


def settings_problems(settings: Settings) -> List[str]:
    problems = []
    for row in reviewers(settings):
        if not row.opts.get("run"):
            problems.append("%s: reviewer %s needs run=\"<command>\"" % (row.where(), row.name))
        spec = row.opts.get("session", "json:session_id")
        if spec.partition(":")[0] not in ("json", "regex"):
            problems.append("%s: reviewer %s session=%s: use json:<field> or regex:<pattern>" % (row.where(), row.name, spec))
        if row.opts.get("trusted", "no") not in ("yes", "no"):
            problems.append("%s: reviewer %s trusted= must be yes or no" % (row.where(), row.name))
    return problems
