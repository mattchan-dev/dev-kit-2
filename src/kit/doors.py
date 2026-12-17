"""Doors (release 3): actions that need the Owner's yes, run only through `kit door <name>`.

kit-settings rows (read from the target branch, never from the agent's working copy, so a branch cannot edit them).
Each row locks the one command the door runs; nobody passes a command on the command line:
    door  app-store-release   one-way    run="./scripts/release.sh"  [msg="..."]
    door  testflight-upload   ask-first  run="./scripts/upload.sh --internal"

The yes lives in one GitHub issue per repo, "kit: door requests" (opened by the Agent or the Owner; an issue anyone else
opened is ignored). `kit door` posts a request comment there with an id (a hash of the door, the locked command and,
for one-way doors, the commit). The Owner answers in a comment of their own:
    kit door yes <id>                          one-way: this one run; ask-first: this request for a day
    kit door yes ask-first [until YYYY-MM-DD]  every ask-first door (batch); never a one-way door
    kit door yes <door-name> [until ...]       one ask-first door (batch)
Only comments written by the Owner's account, and never edited by another account, count. A batch yes lasts until its
date, else one day. A one-way yes covers one run: `kit door` posts `kit door used <id>` before running it, and that
spends every earlier yes for the id; only `used` markers from the Agent or the Owner count, so nobody else can spend one.
One-way requests carry the preflight checklist with every habit marked. Everything posted to the issue is scrubbed.
"""
import datetime
import hashlib
import re
import shlex
import time
from typing import Dict, Iterable, List, Optional, Tuple

from kit import errors, preflight, secretguard
from kit.settings import Row, Settings

ISSUE_TITLE = "kit: door requests"
KINDS = ("one-way", "ask-first")
BATCH_DAYS = 1
YES = re.compile(r"^\s*kit door yes\s+(?P<what>[A-Za-z0-9._-]+)(?:\s+until\s+(?P<until>\d{4}-\d{2}-\d{2}))?\s*$", re.I | re.M)
USED = re.compile(r"^\s*kit door used\s+(?P<id>[0-9a-f]{12})\s*$", re.M)


def door_rows(settings: Settings) -> Dict[str, Row]:
    rows = {}
    for row in settings.of("door"):
        kind = row.args[1] if len(row.args) > 1 else ""
        if kind not in KINDS:
            raise errors.KitError("%s: door %s needs a kind, one-way or ask-first" % (row.where(), row.name))
        command_of(row)
        rows[row.name] = row
    return rows


def kind_of(row: Row) -> str:
    return row.args[1]


def command_of(row: Row) -> List[str]:
    """The one command this door runs, locked in its kit-settings row (`run="..."`)."""
    line = row.opts.get("run", "").strip()
    try:
        words = shlex.split(line)
    except ValueError as exc:
        raise errors.KitError("%s: door %s run=%r does not parse (%s)" % (row.where(), row.name, line, exc))
    if not words:
        raise errors.KitError("%s: door %s needs run=\"<command>\": the one command it may run" % (row.where(), row.name))
    return words


def request_id(repo: str, name: str, command: List[str], kind: str, commit: str) -> str:
    parts = [repo, name, "\0".join(command)] + ([commit] if kind == "one-way" else [])
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:12]


def until_end(until: str) -> Optional[float]:
    """End of the `until` day (UTC), or None for a date that does not exist (e.g. 2026-13-45)."""
    try:
        day = datetime.datetime.strptime(until, "%Y-%m-%d")
    except ValueError:
        return None
    return day.replace(tzinfo=datetime.timezone.utc).timestamp() + 86400


def approval(comments: List[Dict], owner: str, rid: str, name: str, kind: str, now: Optional[float] = None,
             markers_from: Iterable[str] = ()) -> Tuple[bool, str]:
    """(approved, why) from the doors issue's comments (oldest first).

    A comment counts only if the Owner wrote it and nobody else edited it (`tampered`). A `used` marker counts only
    from the Owner or the accounts in markers_from (the Agent), and spends the yes comments before it."""
    now = time.time() if now is None else now
    if not owner:
        return False, "kit-settings names no Owner (`role owner github=...`)"
    marker_authors = {owner} | {a for a in markers_from if a}
    spent_at = -1
    for index, comment in enumerate(comments):
        if comment.get("author") in marker_authors and not comment.get("tampered"):
            if any(m.group("id") == rid for m in USED.finditer(comment.get("body") or "")):
                spent_at = index
    for index, comment in enumerate(comments):
        if comment.get("author") != owner or comment.get("tampered"):
            continue
        for match in YES.finditer(comment.get("body") or ""):
            what = match.group("what")
            if what == rid:
                if kind == "one-way" and index < spent_at:
                    continue
                if kind == "ask-first" and now - comment["created_at"] > BATCH_DAYS * 86400:
                    continue
                return True, "the Owner said yes to request %s" % rid
            if kind == "one-way":
                continue
            if what.lower() in ("ask-first", name.lower()):
                until = match.group("until")
                end = until_end(until) if until else comment["created_at"] + BATCH_DAYS * 86400
                if end is not None and now <= end:
                    return True, "the Owner's batch yes (%s) covers it" % what
    if kind == "one-way" and spent_at >= 0:
        return False, "request %s was already used; a one-way door needs a new yes for every run" % rid
    return False, "no yes from the Owner yet"


def mark_tampered(gh, repo: str, comments: List[Dict]) -> List[Dict]:
    """Flag comments that someone other than their author edited (their text is not the author's own any more)."""
    for comment in comments:
        if comment.get("edited"):
            editors = {r.get("editor") for r in gh.comment_revisions(repo, comment["id"])}
            comment["tampered"] = bool(editors - {comment["author"]})
    return comments


REQUEST = re.compile(r"<!-- kit:door-request (?P<id>[0-9a-f]{12}) -->\s*\n### Door request `[0-9a-f]{12}`: (?P<name>\S+) "
                     r"\((?P<kind>one-way|ask-first)\)[\s\S]*?^Commit: `(?P<commit>[0-9a-f]+)`", re.M)


def one_way_requests(comments: List[Dict], owner: str, authors: Iterable[str], commits: Iterable[str]) -> List[Tuple[str, bool]]:
    """(request id, the Owner said yes) for each one-way door request on one of these commits. Only requests the Agent
    or the Owner posted, and yes comments the Owner wrote, count; nobody else edited either. A yes that was spent by
    the run it allowed still counts here: the question is whether the Owner agreed."""
    posters = {a for a in authors if a} | {owner}
    wanted = [c for c in commits if c]
    found: Dict[str, bool] = {}
    for comment in comments:
        if comment.get("author") not in posters or comment.get("tampered"):
            continue
        match = REQUEST.search(comment.get("body") or "")
        if match and match.group("kind") == "one-way" and any(c.startswith(match.group("commit")) for c in wanted):
            found.setdefault(match.group("id"), False)
    for comment in comments:
        if comment.get("author") == owner and not comment.get("tampered"):
            for yes in YES.finditer(comment.get("body") or ""):
                if yes.group("what") in found:
                    found[yes.group("what")] = True
    return sorted(found.items())


def request_text(rid: str, name: str, kind: str, command: List[str], commit: str, msg: str, checklist: str,
                 where: str = "") -> str:
    lines = ["<!-- kit:door-request %s -->" % rid, "### Door request `%s`: %s (%s)" % (rid, name, kind), "",
             "Command: `%s`" % shlex.join(command).replace("`", "'"), "Commit: `%s`%s" % (commit[:12], where)]
    if msg:
        lines += ["", " ".join(msg.split())]
    if checklist:
        lines += ["", checklist]
    if kind == "ask-first":
        lines += ["", "Owner: reply `kit door yes %s` to allow this command through this door for one day." % rid,
                  "Or allow every ask-first door for a while: `kit door yes ask-first until YYYY-MM-DD`."]
    else:
        lines += ["", "Owner: reply `kit door yes %s` to allow exactly one run on this commit." % rid,
                  "One-way door: no batch yes; every run needs a new yes."]
    return secretguard.scrub("\n".join(lines)) + "\n"


def used_text(rid: str, command: List[str], commit: str) -> str:
    return secretguard.scrub("kit door used %s\n\nRan `%s` at commit `%s`." % (rid, shlex.join(command).replace("`", "'"), commit[:12]))


def checklist(habits: List[str], marks: List[str]) -> Tuple[str, List[str]]:
    """The preflight list for a one-way request, and the habits still unmarked."""
    decided = preflight.parse_marks("\n".join("- " + m for m in marks))
    text = preflight.template(habits, decided)
    return text, preflight.check_body(text, habits)


def settings_problems(settings: Settings) -> List[str]:
    try:
        door_rows(settings)
    except errors.KitError as exc:
        return [str(exc)]
    return []
