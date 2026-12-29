"""Property row "to fix list": what tofix.render writes, its readers (ITEM_LINE, open_count, is_for_head, owner_ticks)
read back. Ids come back in order with the tag, who raised each item and its text on the same line; the open count and
the open ids are what the agent owes, a note that is no longer owed (after the tidy-up push, past the round limit) reads
back with its reason; only the Owner's own ticks count, whoever else edits the comment and in whatever order; and when the
next head's full check fails (no review runs on it), collect keeps every finding of the Runner's stored reviews of the
last reviewed head, with the id it had, beside the failed check."""
import random
import sys
from typing import Any, Dict, List

from prop import PLAIN, run, words

from kit import tofix

OWNER, AGENT, BOT, STRANGER = "owner", "agent", "kit-gatekeeper[bot]", "stranger"
RAISED = {"check": ["Runner full check"], "owner": ["Owner comment", "Owner request-changes review"],
          "question": ["reviewer codex" + tofix.ADVICE],
          "blocker": ["reviewer claude", "reviewer codex" + tofix.ADVICE], "should-fix": ["reviewer claude", "reviewer agy" + tofix.ADVICE],
          "note": ["reviewer claude", "reviewer claude" + tofix.EARLIER]}
TOOLS = ["claude", "codex", "agy"]


def hexid(rng: random.Random, size: int) -> str:
    return "".join(rng.choice("0123456789abcdef") for _ in range(size))


def some_items(rng: random.Random, count: int) -> List[Dict[str, Any]]:
    items, seen = [], set()
    while len(items) < count:
        ident = hexid(rng, 8)
        if ident in seen:
            continue
        seen.add(ident)
        tag = rng.choice(list(RAISED))
        raised = rng.choice(RAISED[tag])
        items.append({"id": ident, "tag": tag, "raised": raised, "text": tofix.short(words(rng, 1, 12)),
                      "trusted": tag != "owner" and tofix.ADVICE not in raised,
                      "answer": tofix.short(words(rng, 1, 5)) if rng.random() < 0.3 else "",
                      "spare": rng.choice(["", tofix.SPARE_TIDIED, tofix.SPARE_LIMIT, tofix.SPARE_NO_AGENT]) if tag == "note" else ""})
    return items


def edit(text: str, ident: str, ticked: bool) -> str:
    return text.replace("- [%s] `%s`" % (" x"[not ticked], ident), "- [%s] `%s`" % (" x"[ticked], ident))


def round_trip(rng: random.Random) -> None:
    items = some_items(rng, rng.randint(0, 12))
    ticks = {i["id"]: True for i in items if rng.random() < 0.3}
    head, other = hexid(rng, 40), hexid(rng, 40)
    limit = rng.randint(1, 12)
    stopped = rng.random() < 0.2
    text = tofix.render(items, ticks, head, rng.randint(1, limit), limit, stopped)
    lines = [line for line in text.splitlines() if tofix.ITEM_LINE.match(line)]
    assert [tofix.ITEM_LINE.match(line).group("id") for line in lines] == [i["id"] for i in items], "ids changed in the round trip:\n%s" % text
    for line, item in zip(lines, items):
        assert "**%s** (%s): %s" % (item["tag"], item["raised"], tofix.plain(item["text"])) in line, "item changed in the round trip: %s" % line
        assert tofix.parse_line(line)["spare"] == item["spare"], "a note's not-owed reason changed in the round trip: %s" % line
    assert tofix.open_count(text) == (0 if stopped else len(tofix.open_for_agent(items, ticks)))
    assert tofix.open_ids(text) == [i["id"] for i in tofix.open_for_agent(items, ticks)], "the list's open ids are not what the agent owes"
    assert tofix.is_for_head(text, head) and not tofix.is_for_head(text, other)
    assert tofix.owner_ticks([{"editor": BOT, "body": text}], OWNER) == {i["id"]: False for i in items}, "the bot's own ticks counted"


def only_owner_ticks(rng: random.Random) -> None:
    items = some_items(rng, rng.randint(1, 8))
    text = tofix.render(items, {}, hexid(rng, 40), 1, 3, False)
    revisions = [{"editor": BOT, "body": text}]
    owner_says: Dict[str, bool] = {}
    for _ in range(rng.randint(1, 12)):
        ident = rng.choice(items)["id"]
        editor = rng.choice([OWNER, STRANGER, AGENT, BOT])
        if editor == BOT:
            keep = tofix.owner_ticks(revisions, OWNER)
            text = tofix.render(items, keep, hexid(rng, 40), 1, 3, False)
        else:
            ticked = rng.random() < 0.7
            before = text
            text = edit(text, ident, ticked)
            if text != before:
                owner_says[ident] = ticked and editor == OWNER
        revisions.append({"editor": editor, "body": text})
    got = tofix.owner_ticks(revisions, OWNER)
    want = {i["id"]: owner_says.get(i["id"], False) for i in items}
    assert got == want, "ticks %r, the Owner's own %r" % (got, want)


def stored_reviews(rng: random.Random, head: str, base: str, least: int = 0) -> List[Dict[str, Any]]:
    reviews = []
    for tool in rng.sample(TOOLS, rng.randint(least, len(TOOLS))):
        findings = [{"tag": rng.choice(["blocker", "should-fix", "note", "praise"]), "text": words(rng, 1, 8)} for _ in range(rng.randint(0, 5))]
        reviews.append({"tool": tool, "head": head, "base": base, "counts": rng.random() < 0.5, "findings": findings})
    return reviews


def check_failure_keeps_review_items(rng: random.Random) -> None:
    earlier_head, base, head = hexid(rng, 40), hexid(rng, 40), hexid(rng, 40)
    earlier = stored_reviews(rng, earlier_head, base)
    record = {"pr_head": earlier_head, "base": base, "results": []}
    before = tofix.collect(record, earlier, [], [], OWNER, AGENT)
    failed = dict(record, pr_head=head, results=[{"name": rng.choice(["merge", "tests"]), "ok": False, "lines": ["conflict"]}])
    answers = [i for i in before if rng.random() < 0.3]
    comments = [{"id": 1, "author": AGENT, "body": "\n".join("kit answer %s: fixed" % i["id"] for i in answers)}]
    found = tofix.collect(failed, [], comments, [], OWNER, AGENT, earlier)
    assert [(i["id"], i["text"], i["trusted"]) for i in found if i["tag"] != "check"] == [(i["id"], i["text"], i["trusted"]) for i in before], \
        "review items dropped or changed by a failed check"
    assert len([i for i in found if i["tag"] == "check"]) == 1
    assert all(i["raised"].endswith(tofix.EARLIER) for i in found if i["tag"] != "check")
    assert {i["id"] for i in found if i["answer"]} == {i["id"] for i in answers}
    reviewed = stored_reviews(rng, head, base, 1)
    assert tofix.collect(dict(failed, results=[]), reviewed, [], [], OWNER, AGENT, earlier) == tofix.collect(dict(failed, results=[]), reviewed, [], [], OWNER, AGENT), \
        "a reviewed head still carried the earlier items"


def check(rng: random.Random) -> None:
    round_trip(rng)
    only_owner_ticks(rng)
    check_failure_keeps_review_items(rng)


if __name__ == "__main__":
    sys.exit(run("to fix list", "tests/props/to_fix_list.py", check))
