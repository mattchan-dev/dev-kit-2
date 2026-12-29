"""The "To fix" list (one Gatekeeper comment per PR) and the review loop around it.

Items, each with who raised it:
    check                       a failed check in the Runner's full check of the head
    blocker, should-fix, note   a reviewer row's finding on the head (`BLOCKER:`, `SHOULD-FIX:`, `NOTE:` lines);
                                `CHALLENGE: <habit>: why` challenges a preflight mark and counts as should-fix
    owner                       an Owner comment on the PR, or the text of an Owner request-changes review
Only the Owner's own comments and the Gatekeeper's own results count: on a public repo anyone else's comment is ignored.
Check and review items belong to one head, so a new push brings fresh ones; until the new head has a review (its full
check failed, so none ran), the reviewer items of the last reviewed head stay, marked "earlier head". Owner items stay until the Owner ticks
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

Notes are fixed in the PR that raised them: a note is owed like any other item, so the agent fixes it (`fixed in
<sha>`), declines it (`won't fix: <reason>`), or files one that belongs outside the PR with `kit backlog add` (`logged:
<path>`). The first round whose review has only notes is the PR's tidy-up round: the agent fixes those notes in one more
push, and from the next head on notes are shown but not owed (`spare`), so the loop ends there unless that review finds a
blocker or a should-fix. Notes are not owed past the round limit either. Nothing keeps a note after the merge.

Rounds: each new head the Runner checks is a round, and so is a same-head re-review after the agent's defer or won't-fix
answers. After `option review-rounds` rounds (default 3) the loop stops: nothing wakes the agent again, no more
reviews run on that head, and the sign-off box asks the Owner.
"""
import hashlib
import re
from typing import Any, Dict, List, Optional

from kit import preflight, review, secretguard
from kit.settings import Settings

MARKER = "<!-- kit:to-fix -->"
ROUNDS_OPTION = "review-rounds"
QUIET_OPTION = "answer-quiet-seconds"
DEFAULT_QUIET = 300
DEFAULT_ROUNDS = 3
ANSWER = re.compile(r"^\s*kit answer\s+(?P<id>[0-9a-f]{8})\s*:\s*(?P<text>.+?)\s*$", re.M)
OVERRIDE = re.compile(r"^\s*owner-override:\s*(?P<reason>\S.*?)\s*$", re.M | re.I)
REVIEW_REQUEST = re.compile(r"^\s*request-review\s*$", re.I)
SETTLING = re.compile(r"^(defer|won['\u2019]t fix|wont fix)\b", re.I)
ITEM_LINE = re.compile(r"^\s*[-*]\s*\[(?P<mark>[ xX])\]\s*`(?P<id>[0-9a-f]{8})`")
TAG_PART = re.compile(r"\s*\*\*(?P<tag>[a-z-]+)\*\*")
BLOCKS_SUFFIX = " — **blocks the merge**"
SUFFIXES = tuple((name, re.compile(start + r"(?P<value>(?:(?! — ).)*?)" + end + "$")) for name, start, end in
                 (("spare", r" — _not owed: ", r"_"), ("rejected", r" — _rejected: ", r"_"),
                  ("accepted", r" — _reviewer accepted \(", r"\)_"), ("answer", r" — _answer: ", r"_")))
OPEN_LINE = re.compile(r"^Open for the agent: (?P<count>\d+)", re.M)
HEAD_LINE = "head `%s`"
STOPPED_LINE = "Loop stopped: the Owner decides."
QUESTION_LINE = "Awaiting evidence. Reply with"
QUESTION_WAIT = 600
TEXT_LIMIT = 400
ADVICE = ", advice only"
EARLIER = ", earlier head"
SPARE_TIDIED = "the tidy-up push is done"
SPARE_LIMIT = "round limit reached"
SPARE_NO_AGENT = "not the Agent's PR"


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
            pr_reviews: List[Dict[str, Any]], owner: str, agent: str,
            earlier: Optional[List[Dict[str, Any]]] = None, spare: str = "") -> List[Dict[str, Any]]:
    """Every item for this PR as it is now, with the Agent's latest answer to each. earlier is the Runner's stored
    reviews of the last head it reviewed: while this head and target tip have none (the full check failed, so no review
    ran), their findings stay, with the ids they had, so a failed check never drops open review items. spare is why
    notes are no longer owed on this head (`spare_reason`), or "" while they are."""
    head, base = record.get("pr_head", ""), record.get("base")
    items: List[Dict[str, Any]] = []

    def add(tag: str, raised: str, text: str, key: str, trusted: bool = False, tool: str = "") -> None:
        stable = item_id(tag, key) if tag == "owner" else item_id(tag, key, text)
        items.append({"id": stable, "tag": tag, "raised": raised, "text": short(text), "trusted": trusted, "answer": "", "tool": tool})

    for result in record.get("results", []):
        if not result.get("ok") and not result.get("advisory"):
            lines = result.get("lines") or []
            add("check", "Runner full check", "%s failed%s" % (result["name"], (": " + lines[0]) if lines else ""), head)
    current = review.current(reviews, head, base)
    for done in current or earlier or []:
        trusted = bool(done.get("counts"))
        raised = "reviewer %s%s%s" % (done.get("tool"), "" if trusted else ADVICE, "" if current else EARLIER)
        for finding in done.get("findings") or []:
            if finding.get("tag") in review.FINDING_TAGS:
                add(finding["tag"], raised, finding["text"], "%s:%s" % (done.get("head"), done.get("tool")), trusted, done.get("tool", ""))
        if current:
            for text in done.get("questions", []):
                add("question", raised, text, "%s:%s:%s:%s" % (base, head, done["tool"], done.get("question_scope", "")),
                    tool=done["tool"])
    approvals = [r.get("submitted_at") or 0.0 for r in pr_reviews if owner and r.get("user") == owner and r.get("state") == "APPROVED"]
    approved_at = max(approvals) if approvals else None
    for comment in comments:
        if approved_at is not None and (comment.get("created_at") or 0.0) <= approved_at:
            continue
        if owner and comment.get("author") == owner and (OVERRIDE.match(comment.get("body") or "")
                                                         or REVIEW_REQUEST.match(comment.get("body") or "")):
            continue
        if owner and comment.get("author") == owner and not comment.get("tampered") and "<!-- kit:" not in (comment.get("body") or ""):
            add("owner", "Owner comment", comment.get("body") or "", "comment:%s" % comment.get("id"))
    for done in pr_reviews:
        if approved_at is not None and (done.get("submitted_at") or 0.0) <= approved_at:
            continue
        if owner and done.get("user") == owner and done.get("state") == "CHANGES_REQUESTED":
            add("owner", "Owner request-changes review", done.get("body") or "changes requested (no text)", "review:%s" % done.get("id"))
    answers = agent_answers(comments, agent)
    batch = [r for r in current if r.get("questions")]
    replies = evidence_replies(comments, agent, batch[0].get("asked_at", 0)) if batch else {}
    accepted: Dict[tuple, str] = {}
    rejected: Dict[tuple, tuple] = {}
    for done in review.current(reviews, head, base):
        if done.get("counts"):
            tool, seen = done.get("tool", ""), done.get("answered") or {}
            for found in done.get("accepted_answers") or []:
                accepted[(tool, found)] = seen.get(found)
            for found, why in (done.get("rejected_answers") or {}).items():
                rejected[(tool, found)] = (why, seen.get(found))
    for item in items:
        item["answer"] = (replies.get(item["id"], {}).get("text", "") if item["tag"] == "question"
                          else answers.get(item["id"], ""))
        if spare and item["tag"] == "note":
            item["spare"] = spare
        if item["answer"] and SETTLING.match(item["answer"]) and item["tag"] in ("blocker", "should-fix"):
            shown, mine = plain(item["answer"]), (item.get("tool", ""), item["id"])
            if mine in rejected and rejected[mine][1] == shown:
                item["rejected"] = short(rejected[mine][0] or "no reason given")
            elif mine in accepted and accepted[mine] == shown:
                item["accepted"] = mine[0]
    return items


def last_answer_at(comments: List[Dict[str, Any]], agent: str) -> float:
    """When the agent last posted a `kit answer` comment (0 when never)."""
    times = [comment.get("created_at") or 0.0 for comment in comments
             if agent and comment.get("author") == agent and not comment.get("tampered") and ANSWER.search(comment.get("body") or "")]
    return max(times) if times else 0.0


def answer_quiet(settings: Settings) -> float:
    """Seconds after the agent's last answer before a same-head re-review starts (`option answer-quiet-seconds`), so a
    defer's push or a run of answers lands first instead of each costing a review and a round."""
    try:
        return max(0.0, float(settings.option(QUIET_OPTION, str(DEFAULT_QUIET))))
    except ValueError:
        return float(DEFAULT_QUIET)


def owner_ticks(revisions: List[Dict[str, str]], owner: str) -> Dict[str, bool]:
    """{item id: ticked by the Owner} from the comment's edit history (see preflight.owner_ticks)."""
    keyed = []
    for revision in revisions:
        lines = ["- [%s] %s" % (m.group("mark"), m.group("id")) for m in map(ITEM_LINE.match, (revision["body"] or "").splitlines()) if m]
        keyed.append({"editor": revision["editor"], "body": "\n".join(lines)})
    return preflight.owner_ticks(keyed, owner)


def open_for_agent(items: List[Dict[str, Any]], ticks: Dict[str, bool]) -> List[Dict[str, Any]]:
    """Items the agent still owes a fix or an answer: not ticked, not a spare note, and not answered or the answer rejected."""
    return [i for i in items if not i.get("spare") and not ticks.get(i["id"]) and (not i["answer"] or i.get("rejected"))]


def only_notes(reviews: List[Dict[str, Any]]) -> bool:
    """True when these reviews of one head raised at least one note and no blocker, should-fix or challenge."""
    if any(r.get("questions") or (r.get("clarification") and not r.get("finished")) for r in reviews):
        return False
    tags = [finding.get("tag") for done in reviews for finding in done.get("findings") or []]
    return "note" in tags and all(tag == "note" for tag in tags)


def spare_reason(head: str, tidy_head: str, round_number: int, limit: int, by_agent: bool = True) -> str:
    """Why notes are not owed on this head ("" while they are): no agent session follows a PR the Agent did not write,
    the PR's tidy-up round was an earlier head, or the round limit is reached."""
    if not by_agent:
        return SPARE_NO_AGENT
    if tidy_head and tidy_head != head:
        return SPARE_TIDIED
    return SPARE_LIMIT if round_number >= limit else ""


def render(items: List[Dict[str, Any]], ticks: Dict[str, bool], head: str, round_number: int, limit: int, stopped: bool) -> str:
    owed = open_for_agent(items, ticks)
    lines = [MARKER, "### To fix", "",
             "Round %d of %d, %s. Owner: tick an item to accept or override it." % (round_number, limit, HEAD_LINE % head[:10]), ""]
    if stopped:
        remaining = "1 item still needs" if len(owed) == 1 else "%d items still need" % len(owed)
        lines += ["**Round limit reached (%d). %s a decision.** Automatic follow-up has stopped. "
                  "The Owner decides whether to continue. A new push starts another check and review." % (limit, remaining), ""]
    elif any(item["tag"] != "question" for item in owed):
        lines += ["Agent: check related cases and test the fixes together before one push. "
                  "Keep fixes within this PR’s scope. Explain unrelated requests with `kit answer` "
                  "and leave that work out of this PR.", ""]
    if any(i["tag"] == "question" for i in items):
        lines.append(QUESTION_LINE + " `kit answer <id> \"<fact and evidence for this revision>\"`. "
                     "Answer together in one comment. An evidence-only reply needs no push.\n")
    if not items:
        lines.append("Nothing to fix.")
    for item in items:
        note = (" — _answer: %s_" % plain(item["answer"])) if item["answer"] else ""
        note += (" — _reviewer accepted (%s)_" % plain(item["accepted"])) if item.get("accepted") else ""
        note += (" — _rejected: %s_" % plain(item["rejected"])) if item.get("rejected") else ""
        note += (" — _not owed: %s_" % plain(item["spare"])) if item.get("spare") else ""
        note += " — **blocks the merge**" if blocks_merge(item) and not ticks.get(item["id"]) else ""
        lines.append("- [%s] `%s` **%s** (%s): %s%s" % ("x" if ticks.get(item["id"]) else " ", item["id"], item["tag"], item["raised"],
                                                       plain(item["text"]), note))
    lines += ["", "Open for the agent: %d" % (0 if stopped else len(owed))]
    if stopped:
        lines.append(STOPPED_LINE)
    return secretguard.scrub("\n".join(lines)) + "\n"


def plain(text: str) -> str:
    """Free text as a list line shows it: " — " is kept for the kit's own suffixes, so they always read back."""
    return re.sub(r"(?<!\S)—(?!\S)", "-", text or "")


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


def blockers_cleared(items: List[Dict[str, Any]], ticks: Dict[str, bool]) -> List[str]:
    """The trusted tools whose "changes" verdict now counts as approval: each raised at least one blocker, and every
    blocker it raised is ticked by the Owner or accepted by a reviewer. A tool that asked for changes without a blocker
    is never on the list."""
    tools: Dict[str, bool] = {}
    for item in items:
        if item["tag"] == "blocker" and item.get("trusted") and item.get("tool"):
            done = bool(ticks.get(item["id"]) or item.get("accepted"))
            tools[item["tool"]] = tools.get(item["tool"], True) and done
    return sorted(tool for tool, done in tools.items() if done)


def review_requested(comments: List[Dict[str, Any]], owner: str) -> bool:
    """The Owner asked for a peer review of a PR that `skip-review` would exempt: a comment of theirs, unedited, whose
    whole text is `request-review`. It stands for every later head of the PR."""
    return any(owner and comment.get("author") == owner and not comment.get("tampered")
               and REVIEW_REQUEST.match(comment.get("body") or "") for comment in comments)


def owner_override(comments: List[Dict[str, Any]], owner: str, since: float = 0.0) -> str:
    """The reason in the Owner's latest `owner-override: <reason>` comment posted at or after `since` (when the Runner
    first saw the head), or "". A reason given for an earlier head does not carry over to a new push."""
    reason = ""
    for comment in comments:
        match = OVERRIDE.match(comment.get("body") or "")
        if match and owner and comment.get("author") == owner and not comment.get("tampered") \
                and (comment.get("created_at") or 0.0) >= since:
            reason = short(match.group("reason"))
    return reason


def open_count(comment_body: str) -> Optional[int]:
    match = OPEN_LINE.search(comment_body or "")
    return int(match.group("count")) if match else None


def parse_line(line: str) -> Optional[Dict[str, str]]:
    """The parts of a rendered item line that the kit writes itself: mark, id, tag, and the answer and rejection
    suffixes, taken from the end of the line so that words inside the item's own text never count."""
    match = ITEM_LINE.match(line)
    if not match:
        return None
    rest = line[match.end():]
    tag = TAG_PART.match(rest)
    parts = {"mark": match.group("mark"), "id": match.group("id"), "tag": tag.group("tag") if tag else "",
             "answer": "", "accepted": "", "rejected": "", "spare": ""}
    rest = rest.rstrip()
    if rest.endswith(BLOCKS_SUFFIX):
        rest = rest[:-len(BLOCKS_SUFFIX)]
    for name, suffix in SUFFIXES:
        found = suffix.search(rest)
        if found:
            parts[name] = found.group("value")
            rest = rest[:found.start()]
    return parts


def evidence_replies(comments: List[Dict[str, Any]], agent: str, asked_at: float) -> Dict[str, Dict[str, Any]]:
    """Bind the displayed answer to the unedited author comment received before this batch expired."""
    replies = {}
    for comment in comments:
        if (not agent or comment.get("author") != agent or comment.get("edited") or comment.get("tampered")
                or not comment.get("id") or not asked_at
                or not int(asked_at) <= comment.get("created_at", 0) <= asked_at + QUESTION_WAIT):
            continue
        for match in ANSWER.finditer(comment.get("body") or ""):
            replies[match["id"]] = {"comment": comment.get("id"), "text": short(match["text"])}
    return replies


def agent_answers(comments: List[Dict[str, Any]], agent: str) -> Dict[str, str]:
    """{item id: the agent's latest `kit answer` text}."""
    answers: Dict[str, str] = {}
    for comment in comments:
        if agent and comment.get("author") == agent and not comment.get("tampered"):
            for match in ANSWER.finditer(comment.get("body") or ""):
                answers[match.group("id")] = short(match.group("text"))
    return answers


def settling_pairs(items: List[Dict[str, Any]], answers: Optional[Dict[str, str]] = None,
                   reviewed: Optional[List[Dict[str, Any]]] = None, release_pin: bool = False) -> List[tuple]:
    """Keep the key stable after acceptance. A release pin needs approval even from advisory reviewers."""
    found = {i["id"]: i["answer"] for i in items
             if i["answer"] and i["tag"] in ("blocker", "should-fix") and (release_pin or i.get("trusted"))}
    seen = {found_id for done in reviewed or [] if release_pin or done.get("counts") for found_id in (done.get("answered") or {})}
    for found_id in seen:
        if found_id not in found and (answers or {}).get(found_id):
            found[found_id] = answers[found_id]
    return sorted((found_id, plain(text)) for found_id, text in found.items() if SETTLING.match(text))


def open_ids(comment_body: str, *, whole_question_batch: bool = False) -> List[str]:
    """Ids of the items the list shows as still owed by the agent: not ticked, not a spare note, and not answered or the
    answer rejected (a rejected answer keeps its place on the line, so the re-review key does not move; its open id carries
    a hash of the answer and reason, so each new rejection is a new wake). The watcher keys a batch on all
    its questions so a partial reply does not start a second author session."""
    found = []
    for line in (comment_body or "").splitlines():
        parts = parse_line(line)
        if parts and whole_question_batch and parts["tag"] == "question":
            found.append(parts["id"])
        elif parts and parts["mark"] == " " and not parts["spare"] and (not parts["answer"] or parts["rejected"]):
            found.append(parts["id"] + (":rejected:" + rejection_tag(parts) if parts["rejected"] else ""))
    return found


def rejection_tag(parts: Dict[str, Any]) -> str:
    """A short hash of a rejected item's answer and reason: a second rejection of a new answer gives a new open id, so
    the agent is woken again on the same head."""
    return hashlib.sha1(("%s\n%s" % (parts["answer"], parts["rejected"])).encode("utf-8")).hexdigest()[:8]


def is_for_head(comment_body: str, head: str) -> bool:
    return (HEAD_LINE % head[:10]) in (comment_body or "")


def loop_sign_off(state: Dict[str, Any]) -> List[tuple]:
    if not state.get("stopped"):
        return []
    return [("loop", "review loop stopped after %d rounds with To fix items still open: Owner, decide" % state["limit"], "")]
