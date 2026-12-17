"""Doors (release 3): actions that need the Owner's yes, run only through `kit door <name>`.

kit-settings rows (read from the target branch, never from the agent's working copy, so a branch cannot edit them).
Each row locks the one command the door runs; nobody passes a command on the command line:
    door  app-store-release   one-way    run="./scripts/release.sh"  [msg="..."]
    door  testflight-upload   two-way    run="./scripts/upload.sh --internal"

The yes lives in one GitHub issue per repo, "kit: door requests" (opened by the Agent or the Owner; an issue anyone else
opened is ignored). `kit door` posts a request comment there with an id (a hash of the door, the locked command and,
for one-way doors, the commit). The Owner answers in a comment of their own:
    kit door yes <id>                          one-way: this one run; two-way: this request for a day
    kit door yes two-way [until YYYY-MM-DD]    every two-way door (batch); never a one-way door
    kit door yes <door-name> [until ...]       one two-way door (batch)
`ask-first` is the old word for two-way: rows and yes comments that say it still work, with a note to use the new word.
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
KINDS = ("one-way", "two-way")
OLD_KINDS = {"ask-first": "two-way"}
BATCH_WORDS = ("two-way",) + tuple(OLD_KINDS)
RESERVED_NAMES = KINDS + tuple(OLD_KINDS)
RELEASE_DOOR = "release-tag"
BATCH_DAYS = 1
YES = re.compile(r"^\s*kit door yes\s+(?P<what>[A-Za-z0-9._-]+)(?:\s+until\s+(?P<until>\d{4}-\d{2}-\d{2}))?\s*$", re.I | re.M)
USED = re.compile(r"^\s*kit door used\s+(?P<id>[0-9a-f]{12})\s*$", re.M)
RELEASE_TAG = re.compile(r"^release-(?P<n>[1-9][0-9]*)$")
TAG_REQUEST = re.compile(r"<!-- kit:tag-request (?P<tag>release-[1-9][0-9]*) (?P<commit>[0-9a-f]{40}) -->")
TAG_RESULT = re.compile(r"<!-- kit:tag-result (?P<request>[0-9]+) (?P<used>[0-9]+|-) (?P<outcome>created|refused) -->")


def door_rows(settings: Settings) -> Dict[str, Row]:
    rows = {}
    for row in settings.of("door"):
        kind = row.args[1] if len(row.args) > 1 else ""
        if kind not in KINDS and kind not in OLD_KINDS:
            raise errors.KitError("%s: door %s needs a kind, one-way or two-way" % (row.where(), row.name))
        if row.name.lower() in RESERVED_NAMES:
            raise errors.KitError("%s: a door may not be named %s: `kit door yes %s` is a batch yes; pick another name"
                                  % (row.where(), row.name, row.name))
        command_of(row)
        rows[row.name] = row
    return rows


def kind_of(row: Row) -> str:
    return OLD_KINDS.get(row.args[1], row.args[1])


def settings_notes(settings: Settings) -> List[str]:
    """Old spellings that still work but should change (never a failure)."""
    return ["%s: door %s says %s; rename it to %s (the old word still works)" % (row.where(), row.name, row.args[1], OLD_KINDS[row.args[1]])
            for row in settings.of("door") if len(row.args) > 1 and row.args[1] in OLD_KINDS]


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
                if kind == "two-way" and now - comment["created_at"] > BATCH_DAYS * 86400:
                    continue
                return True, "the Owner said yes to request %s" % rid
            if kind == "one-way":
                continue
            if what.lower() in BATCH_WORDS + (name.lower(),):
                until = match.group("until")
                end = until_end(until) if until else comment["created_at"] + BATCH_DAYS * 86400
                if end is not None and now <= end:
                    why = "the Owner's batch yes (%s) covers it" % what
                    if what.lower() in OLD_KINDS:
                        why += " (note: `kit door yes %s` is the old spelling; next time say `kit door yes %s`)" % (what, OLD_KINDS[what.lower()])
                    return True, why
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
    if kind == "two-way":
        lines += ["", "Owner: reply `kit door yes %s` to allow this command through this door for one day." % rid,
                  "Or allow every two-way door for a while: `kit door yes two-way until YYYY-MM-DD`."]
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


def mark_tampered(gh, repo: str, comments: List[dict]) -> List[dict]:
    """Flag comments that someone other than their author edited (their text is not the author's own any more)."""
    for comment in comments:
        if comment.get("edited"):
            editors = {r.get("editor") for r in gh.comment_revisions(repo, comment["id"])}
            comment["tampered"] = bool(editors - {comment["author"]})
    return comments


def release_numbers(tags: Iterable[str]) -> List[int]:
    return sorted(int(m.group("n")) for m in (RELEASE_TAG.match(t) for t in tags) if m)


def tag_request_text(tag: str, commit: str, checksum: str) -> str:
    return ("<!-- kit:tag-request %s %s -->\n### Tag request: `%s` at `%s`\n\nkit.pyz built twice, the same bytes: `%s`.\n"
            "The Gatekeeper tags it once the Owner's yes and the door's `used` marker for this commit are above."
            % (tag, commit, tag, commit[:12], checksum))


def tag_result_text(decision: Dict) -> str:
    marker = "<!-- kit:tag-result %d %s %s -->" % (decision["request"], decision.get("used") or "-",
                                                    "created" if decision["ok"] else "refused")
    head = "Created tag `%s` at `%s`." % (decision["tag"], decision["commit"][:12]) if decision["ok"] else \
        "Did not tag `%s`: %s." % (decision["tag"], decision["why"])
    return secretguard.scrub(marker + "\n" + head) + "\n"


def tag_decisions(comments: List[Dict], owner: str, markers_from: Iterable[str], gatekeeper: str, rid_for,
                  on_main, existing: Iterable[str]) -> List[Dict]:
    """What the Gatekeeper does with each unanswered tag request in the doors issue (comments oldest first).

    A request is honoured only when it follows a `kit door used <id>` for the release door's request on that commit, an
    Owner yes for that id came after the id's previous `used` (one yes, one run), no earlier request already spent that
    run, the commit is on the target, and the tag is the next release-N. rid_for(commit) gives the request id and
    on_main(commit) says whether the target contains it."""
    trusted = {a for a in markers_from if a} | ({owner} if owner else set())
    answered, spent = set(), set()
    for comment in comments:
        if comment.get("author") == gatekeeper and not comment.get("tampered"):
            for match in TAG_RESULT.finditer(comment.get("body") or ""):
                answered.add(int(match.group("request")))
                if match.group("outcome") == "created" and match.group("used") != "-":
                    spent.add(int(match.group("used")))
    numbers = release_numbers(existing)
    decisions = []
    for index, comment in enumerate(comments):
        if comment.get("author") not in trusted or comment.get("tampered") or comment["id"] in answered:
            continue
        match = TAG_REQUEST.search(comment.get("body") or "")
        if not match:
            continue
        tag, commit = match.group("tag"), match.group("commit")
        decision = {"request": comment["id"], "tag": tag, "commit": commit, "used": None, "ok": False, "why": ""}
        decisions.append(decision)
        rid = rid_for(commit)

        def used_at(i: int) -> bool:
            c = comments[i]
            return c.get("author") in trusted and not c.get("tampered") and \
                any(m.group("id") == rid for m in USED.finditer(c.get("body") or ""))

        used = [i for i in range(index) if used_at(i)]
        if not used:
            decision["why"] = "no `kit door used %s` above it: the %s door did not run on this commit" % (rid, RELEASE_DOOR)
            continue
        last, previous = used[-1], (used[-2] if len(used) > 1 else -1)
        decision["used"] = comments[last]["id"]
        fresh_yes = any(c.get("author") == owner and not c.get("tampered") and
                        any(m.group("what") == rid for m in YES.finditer(c.get("body") or ""))
                        for c in comments[previous + 1:last])
        if not owner or not fresh_yes:
            decision["why"] = "no new yes from the Owner for request %s before the door ran; a one-way yes covers one run" % rid
        elif decision["used"] in spent:
            decision["why"] = "that run of the door already made a tag; a new tag needs a new yes"
        elif not on_main(commit):
            decision["why"] = "commit %s is not on the target branch" % commit[:12]
        elif int(RELEASE_TAG.match(tag).group("n")) != (numbers[-1] if numbers else 0) + 1:
            decision["why"] = "%s is not the next release (the latest is %s)" % (tag, "release-%d" % numbers[-1] if numbers else "none")
        else:
            decision["ok"] = True
            decision["why"] = "the Owner said yes to request %s" % rid
            spent.add(decision["used"])
            numbers.append(int(RELEASE_TAG.match(tag).group("n")))
    return decisions


def settings_problems(settings: Settings) -> List[str]:
    try:
        door_rows(settings)
    except errors.KitError as exc:
        return [str(exc)]
    return []
