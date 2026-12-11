"""Doors (release 3): actions that need the Owner's yes, run only through `kit door <name> -- <command>`.

kit-settings rows (read from the target branch, never from the agent's working copy, so a branch cannot edit them):
    door  app-store-release   one-way     [msg="..."]
    door  testflight-upload   ask-first

The yes lives in one GitHub issue per repo, "kit: door requests". `kit door` posts a request comment there with an id
(a hash of the door, the command and, for one-way doors, the commit). The Owner answers in a comment of their own:
    kit door yes <id>                          one request (the only way through a one-way door)
    kit door yes ask-first [until YYYY-MM-DD]  every ask-first door (batch); never a one-way door
    kit door yes <door-name> [until ...]       one ask-first door (batch)
Only comments written by the Owner's account count. A batch yes lasts until its date, else one day. A one-way yes is
spent once used: `kit door` posts `kit door used <id>` after running it, and a spent id never counts again.
One-way requests carry the preflight checklist with every habit marked.
"""
import datetime
import hashlib
import re
import time
from typing import Dict, List, Optional, Tuple

from kit import errors, preflight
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
        rows[row.name] = row
    return rows


def kind_of(row: Row) -> str:
    return row.args[1]


def request_id(repo: str, name: str, command: List[str], kind: str, commit: str) -> str:
    parts = [repo, name, "\0".join(command)] + ([commit] if kind == "one-way" else [])
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:12]


def approval(comments: List[Dict], owner: str, rid: str, name: str, kind: str, now: Optional[float] = None) -> Tuple[bool, str]:
    """(approved, why) from the doors issue's comments."""
    now = time.time() if now is None else now
    if not owner:
        return False, "kit-settings names no Owner (`role owner github=...`)"
    spent = any(USED.search(c["body"]) and USED.search(c["body"]).group("id") == rid for c in comments)
    for comment in comments:
        if comment["author"] != owner:
            continue
        for match in YES.finditer(comment["body"]):
            what = match.group("what")
            if what == rid:
                if kind == "one-way" and spent:
                    continue
                if kind == "ask-first" and now - comment["created_at"] > BATCH_DAYS * 86400:
                    continue
                return True, "the Owner said yes to request %s" % rid
            if kind == "one-way":
                continue
            if what.lower() in ("ask-first", name.lower()):
                until = match.group("until")
                if until:
                    end = datetime.datetime.strptime(until, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc).timestamp() + 86400
                else:
                    end = comment["created_at"] + BATCH_DAYS * 86400
                if now <= end:
                    return True, "the Owner's batch yes (%s) covers it" % what
    if kind == "one-way" and spent:
        return False, "request %s was already used once; a one-way door needs a new yes every time" % rid
    return False, "no yes from the Owner yet"


def request_text(rid: str, name: str, kind: str, command: List[str], commit: str, msg: str, checklist: str) -> str:
    lines = ["<!-- kit:door-request %s -->" % rid, "### Door request `%s`: %s (%s)" % (rid, name, kind), "",
             "Command: `%s`" % " ".join(command).replace("`", "'"), "Commit: `%s`" % commit[:12]]
    if msg:
        lines += ["", msg]
    if checklist:
        lines += ["", checklist]
    lines += ["", "Owner: reply `kit door yes %s` to allow this one run." % rid]
    if kind == "ask-first":
        lines.append("Or allow every ask-first door for a while: `kit door yes ask-first until YYYY-MM-DD`.")
    else:
        lines.append("One-way door: no batch yes; a yes covers this run only.")
    return "\n".join(lines) + "\n"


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
