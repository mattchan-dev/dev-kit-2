"""The "To fix" list (one Gatekeeper comment per PR) and the review loop around it.

Items, each with who raised it:
    check                       a failed check in the Runner's full check of the head
    blocker, should-fix, note   a reviewer row's finding on the head (`BLOCKER:`, `SHOULD-FIX:`, `NOTE:` lines);
                                `CHALLENGE: <habit>: why` challenges a preflight mark and counts as should-fix
    owner                       an Owner comment on the PR, or the text of an Owner request-changes review
Only the Owner's own comments and the Gatekeeper's own results count: on a public repo anyone else's comment is ignored.
Check and review items belong to one head, so a new push brings fresh ones; until the new head has a review (its full
check failed, so none ran), the open reviewer items of the last list stay, marked "earlier head". Owner items stay until the Owner ticks
them or approves the PR; an Owner approval also settles every Owner comment and request-changes review made before it,
so only what the Owner says after their latest approval is still owed. The Agent answers in a PR comment line `kit answer <id>: <text>` ("fixed in <sha>" or
"won't fix: <reason>"), which `kit answer` posts. A tick counts only when the Owner made it.

Merge gate: an Owner item blocks the merge until the Owner ticks it or approves the PR. A blocker from a trusted
reviewer row (its review counts) blocks until the Owner ticks it; approval alone does not clear it. Any item the Owner
ticks is overridden.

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
ITEM_LINE = re.compile(r"^\s*[-*]\s*\[(?P<mark>[ xX])\]\s*`(?P<id>[0-9a-f]{8})`")
ITEM = re.compile(r"^- \[(?P<mark>[ x])\] `(?P<id>[0-9a-f]{8})` \*\*(?P<tag>[a-z-]+)\*\* \((?P<raised>[^()]*)\): (?P<rest>.*)$")
NOTE_SEP = " \u2014 "
ADVICE = ", advice only"
EARLIER = ", earlier head"
OPEN_LINE = re.compile(r"^Open for the agent: (?P<count>\d+)", re.M)
HEAD_LINE = "head `%s`"
STOPPED_LINE = "Loop stopped: the Owner decides."
TEXT_LIMIT = 400


def item_id(*parts: str) -> str:
    return hashlib.sha1("\0".join(parts).encode()).hexdigest()[:8]


def short(text: str) -> str:
    """One line, capped and safe to post, with no em dash inside, so the notes render adds after NOTE_SEP read back."""
    return review.clean(" ".join((text or "").split()).replace("\u2014", "-"), TEXT_LIMIT)


def rounds_limit(settings: Settings) -> int:
    try:
        return max(1, int(settings.option(ROUNDS_OPTION, str(DEFAULT_ROUNDS))))
    except ValueError:
        return DEFAULT_ROUNDS


def collect(record: Dict[str, Any], reviews: List[Dict[str, Any]], comments: List[Dict[str, Any]],
            pr_reviews: List[Dict[str, Any]], owner: str, agent: str, earlier: str = "") -> List[Dict[str, Any]]:
    """Every item for this PR as it is now, with the Agent's latest answer to each. earlier is the To fix list as the
    Gatekeeper itself last wrote it (never someone else's edit of it): while this head and target tip have no review (its full check failed, so no review ran),
    the reviewer items of that list stay, so a failed check never drops open review items."""
    head, base = record.get("pr_head", ""), record.get("base")
    items: List[Dict[str, Any]] = []

    def add(tag: str, raised: str, text: str, key: str, trusted: bool = False) -> None:
        stable = item_id(tag, key) if tag == "owner" else item_id(tag, key, text)
        items.append({"id": stable, "tag": tag, "raised": raised, "text": short(text), "trusted": trusted, "answer": ""})

    for result in record.get("results", []):
        if not result.get("ok") and not result.get("advisory"):
            lines = result.get("lines") or []
            add("check", "Runner full check", "%s failed%s" % (result["name"], (": " + lines[0]) if lines else ""), head)
    current = review.current(reviews, head, base)
    for done in current:
        trusted = bool(done.get("counts"))
        for finding in done.get("findings") or []:
            if finding.get("tag") in review.FINDING_TAGS:
                add(finding["tag"], "reviewer %s%s" % (done.get("tool"), "" if trusted else ADVICE), finding["text"], "%s:%s" % (head, done.get("tool")), trusted)
    if not current:
        items += [carried(item) for item in parse_items(earlier) if item["tag"] in review.FINDING_TAGS]
    approvals = [r.get("submitted_at") or 0.0 for r in pr_reviews if owner and r.get("user") == owner and r.get("state") == "APPROVED"]
    approved_at = max(approvals) if approvals else None
    for comment in comments:
        if approved_at is not None and (comment.get("created_at") or 0.0) <= approved_at:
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
    for item in items:
        item["answer"] = answers.get(item["id"], "")
    return items


def carried(item: Dict[str, Any]) -> Dict[str, Any]:
    raised = item["raised"] if item["raised"].endswith(EARLIER) else item["raised"] + EARLIER
    return dict(item, raised=raised)


def parse_items(comment_body: str) -> List[Dict[str, Any]]:
    """The items of a rendered To fix list, as render wrote them (the answer and merge notes are left out: collect
    reads the answers again and blocks_merge decides the rest)."""
    items = []
    for line in (comment_body or "").splitlines():
        match = ITEM.match(line)
        if match:
            raised = match.group("raised")
            items.append({"id": match.group("id"), "tag": match.group("tag"), "raised": raised,
                          "text": match.group("rest").split(NOTE_SEP, 1)[0], "answer": "",
                          "trusted": match.group("tag") != "owner" and ADVICE not in raised})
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
        note = (NOTE_SEP + "_answer: %s_" % item["answer"]) if item["answer"] else ""
        note += NOTE_SEP + "**blocks the merge**" if blocks_merge(item) and not ticks.get(item["id"]) else ""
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
        if ticks.get(item["id"]) or not blocks_merge(item):
            continue
        waiting.append("`%s` %s (%s)" % (item["id"], item["tag"], item["raised"]))
    return waiting


def open_count(comment_body: str) -> Optional[int]:
    match = OPEN_LINE.search(comment_body or "")
    return int(match.group("count")) if match else None


def is_for_head(comment_body: str, head: str) -> bool:
    return (HEAD_LINE % head[:10]) in (comment_body or "")


def loop_sign_off(state: Dict[str, Any]) -> List[tuple]:
    if not state.get("stopped"):
        return []
    return [("loop", "review loop stopped after %d rounds with To fix items still open: Owner, decide" % state["limit"])]
