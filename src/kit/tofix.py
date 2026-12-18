"""The "To fix" list (one Gatekeeper comment per PR) and the review loop around it.

Items, each with who raised it:
    check                       a failed check in the Runner's full check of the head
    blocker, should-fix, note   a reviewer row's finding on the head (`BLOCKER:`, `SHOULD-FIX:`, `NOTE:` lines);
                                `CHALLENGE: <habit>: why` challenges a preflight mark and counts as should-fix
    owner                       an Owner comment on the PR, or the text of an Owner request-changes review
Only the Owner's own comments and the Gatekeeper's own results count: on a public repo anyone else's comment is ignored.
Check and review items belong to one head, so a new push brings fresh ones. Owner items stay until the Owner ticks
them or approves the PR; an Owner approval also settles every Owner comment and request-changes review made before it,
so only what the Owner says after their latest approval is still owed. The Agent answers in a PR comment line `kit answer <id>: <text>` ("fixed in <sha>",
"defer: <reason>" with a backlog item, or "won't fix: <reason>"), which `kit answer` posts. A tick counts only when the Owner made it.
An Owner comment that starts with `owner-override:` is the reason for a peer review override, not an item.

Agreement: a trusted reviewer's next review of the head answers each deferred or declined finding with `ACCEPT: <id>` or
`REJECT: <id>: why`. An accepted answer clears that blocker as an Owner tick would; a rejected one is open for the agent
again.

Merge gate: an Owner item blocks the merge until the Owner ticks it or approves the PR. A blocker from a trusted
reviewer row (its review counts) blocks until the Owner ticks it or the reviewer accepts the agent's answer; approval
alone does not clear it. Any item the Owner ticks is overridden. Once every trusted blocker is cleared, the trusted
reviewer's "changes" verdict no longer holds the merge either.

Notes never wake the agent or keep the loop going: only checks, blockers, should-fix and Owner items are owed, so a
review with only notes ends the loop. An agent session that pushes for other items anyway also fixes the small notes
(`fixed in <sha>`) and files the rest with `kit backlog add` (`logged: <path>`); at merge the Runner keeps every note left unanswered, and the nightly
run opens one Gatekeeper PR that adds them to the backlog for a later PR (`unlogged_notes`, `note_backlog_files`).

Rounds: each new head the Runner checks is a round. After `option review-rounds` rounds (default 3) the loop stops:
nothing wakes the agent again, and the sign-off box asks the Owner.
"""
import hashlib
import re
from typing import Any, Dict, List, Optional

from kit import preflight, review, secretguard
from kit.settings import Settings

MARKER = "<!-- kit:to-fix -->"
ROUNDS_OPTION = "review-rounds"
DEFAULT_ROUNDS = 3
ANSWER = re.compile(r"^\s*kit answer\s+(?P<id>[0-9a-f]{8})\s*:\s*(?P<text>.+?)\s*$", re.M)
OVERRIDE = re.compile(r"^\s*owner-override:\s*(?P<reason>\S.*?)\s*$", re.M | re.I)
SETTLING = re.compile(r"^(defer|won't fix|wont fix)\b", re.I)
ITEM_LINE = re.compile(r"^\s*[-*]\s*\[(?P<mark>[ xX])\]\s*`(?P<id>[0-9a-f]{8})`")
OPEN_LINE = re.compile(r"^Open for the agent: (?P<count>\d+)", re.M)
HEAD_LINE = "head `%s`"
STOPPED_LINE = "Loop stopped: the Owner decides."
TEXT_LIMIT = 400


def item_id(*parts: str) -> str:
    return hashlib.sha1("\0".join(parts).encode()).hexdigest()[:8]


def short(text: str) -> str:
    return review.clean(" ".join((text or "").split()), TEXT_LIMIT)


def rounds_limit(settings: Settings) -> int:
    try:
        return max(1, int(settings.option(ROUNDS_OPTION, str(DEFAULT_ROUNDS))))
    except ValueError:
        return DEFAULT_ROUNDS


def collect(record: Dict[str, Any], reviews: List[Dict[str, Any]], comments: List[Dict[str, Any]],
            pr_reviews: List[Dict[str, Any]], owner: str, agent: str) -> List[Dict[str, Any]]:
    """Every item for this PR as it is now, with the Agent's latest answer to each."""
    head, base = record.get("pr_head", ""), record.get("base")
    items: List[Dict[str, Any]] = []

    def add(tag: str, raised: str, text: str, key: str, trusted: bool = False) -> None:
        stable = item_id(tag, key) if tag == "owner" else item_id(tag, key, text)
        items.append({"id": stable, "tag": tag, "raised": raised, "text": short(text), "trusted": trusted, "answer": ""})

    for result in record.get("results", []):
        if not result.get("ok") and not result.get("advisory"):
            lines = result.get("lines") or []
            add("check", "Runner full check", "%s failed%s" % (result["name"], (": " + lines[0]) if lines else ""), head)
    for done in review.current(reviews, head, base):
        trusted = bool(done.get("counts"))
        for finding in done.get("findings") or []:
            if finding.get("tag") in review.FINDING_TAGS:
                add(finding["tag"], "reviewer %s%s" % (done.get("tool"), "" if trusted else ", advice only"), finding["text"], "%s:%s" % (head, done.get("tool")), trusted)
    approvals = [r.get("submitted_at") or 0.0 for r in pr_reviews if owner and r.get("user") == owner and r.get("state") == "APPROVED"]
    approved_at = max(approvals) if approvals else None
    for comment in comments:
        if approved_at is not None and (comment.get("created_at") or 0.0) <= approved_at:
            continue
        if OVERRIDE.match(comment.get("body") or ""):
            continue
        if owner and comment.get("author") == owner and not comment.get("tampered") and "<!-- kit:" not in (comment.get("body") or ""):
            add("owner", "Owner comment", comment.get("body") or "", "comment:%s" % comment.get("id"))
    for done in pr_reviews:
        if approved_at is not None and (done.get("submitted_at") or 0.0) <= approved_at:
            continue
        if owner and done.get("user") == owner and done.get("state") == "CHANGES_REQUESTED":
            add("owner", "Owner request-changes review", done.get("body") or "changes requested (no text)", "review:%s" % done.get("id"))
    answers: Dict[str, str] = {}
    for comment in comments:
        if agent and comment.get("author") == agent and not comment.get("tampered"):
            for match in ANSWER.finditer(comment.get("body") or ""):
                answers[match.group("id")] = short(match.group("text"))
    accepted: Dict[str, str] = {}
    rejected: Dict[str, str] = {}
    for done in review.current(reviews, head, base):
        if done.get("counts"):
            for found in done.get("accepted_answers") or []:
                accepted[found] = done.get("tool", "")
            for found, why in (done.get("rejected_answers") or {}).items():
                rejected[found] = why
    for item in items:
        item["answer"] = answers.get(item["id"], "")
        if item["answer"] and SETTLING.match(item["answer"]) and item["tag"] in ("blocker", "should-fix"):
            if item["id"] in rejected:
                item["rejected"] = short("%s (answer was: %s)" % (rejected[item["id"]] or "no reason given", item["answer"]))
                item["answer"] = ""
            elif item["id"] in accepted:
                item["accepted"] = accepted[item["id"]]
    return items


def owner_ticks(revisions: List[Dict[str, str]], owner: str) -> Dict[str, bool]:
    """{item id: ticked by the Owner} from the comment's edit history (see preflight.owner_ticks)."""
    keyed = []
    for revision in revisions:
        lines = ["- [%s] %s" % (m.group("mark"), m.group("id")) for m in map(ITEM_LINE.match, (revision["body"] or "").splitlines()) if m]
        keyed.append({"editor": revision["editor"], "body": "\n".join(lines)})
    return preflight.owner_ticks(keyed, owner)


def open_for_agent(items: List[Dict[str, Any]], ticks: Dict[str, bool]) -> List[Dict[str, Any]]:
    """Items the agent still owes a fix or an answer: not ticked, not answered, not a note."""
    return [i for i in items if i["tag"] != "note" and not ticks.get(i["id"]) and not i["answer"]]


def render(items: List[Dict[str, Any]], ticks: Dict[str, bool], head: str, round_number: int, limit: int, stopped: bool) -> str:
    owed = open_for_agent(items, ticks)
    lines = [MARKER, "### To fix", "",
             "Round %d of %d, %s. Agent: fix each item and push, or answer it with `kit answer <id> \"won't fix: reason\"`. "
             "Owner: tick an item to accept or override it." % (round_number, limit, HEAD_LINE % head[:10]), ""]
    if stopped:
        lines += ["**Round limit reached (%d):** the loop stops here; the sign-off box asks the Owner." % limit, ""]
    if not items:
        lines.append("Nothing to fix.")
    for item in items:
        note = (" — _answer: %s_" % item["answer"]) if item["answer"] else ""
        note += (" — _reviewer accepted (%s)_" % item["accepted"]) if item.get("accepted") else ""
        note += (" — _rejected: %s_" % item["rejected"]) if item.get("rejected") else ""
        note += " — **blocks the merge**" if blocks_merge(item) and not ticks.get(item["id"]) else ""
        lines.append("- [%s] `%s` **%s** (%s): %s%s" % ("x" if ticks.get(item["id"]) else " ", item["id"], item["tag"], item["raised"],
                                                       item["text"], note))
    lines += ["", "Open for the agent: %d" % (0 if stopped else len(owed))]
    if stopped:
        lines.append(STOPPED_LINE)
    return secretguard.scrub("\n".join(lines)) + "\n"


def blocks_merge(item: Dict[str, Any]) -> bool:
    return item["tag"] == "owner" or (item["tag"] == "blocker" and bool(item.get("trusted")))


def merge_blockers(items: List[Dict[str, Any]], ticks: Dict[str, bool]) -> List[str]:
    """Why the To fix list still blocks the merge (empty when it does not). `collect` already drops the Owner's items
    from before their latest approval, so an Owner item left here was raised after it and clears only with a tick."""
    waiting = []
    for item in items:
        if ticks.get(item["id"]) or not blocks_merge(item) or (item["tag"] == "blocker" and item.get("accepted")):
            continue
        waiting.append("`%s` %s (%s)" % (item["id"], item["tag"], item["raised"]))
    return waiting


def blockers_cleared(items: List[Dict[str, Any]], ticks: Dict[str, bool]) -> bool:
    """Every trusted blocker is ticked by the Owner or accepted by the reviewer (and there is at least one)."""
    trusted = [i for i in items if i["tag"] == "blocker" and i.get("trusted")]
    return bool(trusted) and all(ticks.get(i["id"]) or i.get("accepted") for i in trusted)


def owner_override(comments: List[Dict[str, Any]], owner: str) -> str:
    """The reason in the Owner's latest `owner-override: <reason>` comment, or ""."""
    reason = ""
    for comment in comments:
        match = OVERRIDE.match(comment.get("body") or "")
        if match and owner and comment.get("author") == owner and not comment.get("tampered"):
            reason = short(match.group("reason"))
    return reason


def unlogged_notes(items: List[Dict[str, Any]], number: int) -> List[Dict[str, Any]]:
    """The reviewer notes on this list that no agent answer filed, to keep at merge."""
    return [{"pr": number, "id": i["id"], "text": i["text"], "raised": i["raised"]} for i in items if i["tag"] == "note" and not i["answer"]]


def note_path(note: Dict[str, Any]) -> str:
    from kit import generate
    return "%s/new-note-pr%d-%s-%s.md" % (generate.BACKLOG_DIR, note["pr"], note["id"], generate.slug(note["text"], 32))


def note_backlog_files(notes: List[Dict[str, Any]], today: str) -> Dict[str, str]:
    """One backlog ticket per kept reviewer note, in the format `kit backlog add` writes."""
    files = {}
    for note in notes:
        title = " ".join(note["text"].split())[:80] or "Reviewer note"
        files[note_path(note)] = "# %s\n\nstatus: open\nadded: %s\n\nReviewer note on PR #%d (%s, item %s): %s\n" % (
            title, today, note["pr"], note["raised"], note["id"], note["text"])
    return files


def open_count(comment_body: str) -> Optional[int]:
    match = OPEN_LINE.search(comment_body or "")
    return int(match.group("count")) if match else None


def open_ids(comment_body: str) -> List[str]:
    """Ids of the items the list shows as still owed by the agent: not ticked, not answered, not a note."""
    found = []
    for line in (comment_body or "").splitlines():
        match = ITEM_LINE.match(line)
        if match and match.group("mark") == " " and "_answer:" not in line and "**note**" not in line:
            found.append(match.group("id") + (":rejected" if "_rejected:" in line else ""))
    return found


def is_for_head(comment_body: str, head: str) -> bool:
    return (HEAD_LINE % head[:10]) in (comment_body or "")


def loop_sign_off(state: Dict[str, Any]) -> List[tuple]:
    if not state.get("stopped"):
        return []
    return [("loop", "review loop stopped after %d rounds with To fix items still open: Owner, decide" % state["limit"])]
