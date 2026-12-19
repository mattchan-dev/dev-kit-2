"""Property row "pr body marks": the kit's writer (marks.section, preflight.replace_section, marks.rewrite_body) and its
reader (preflight.parse_marks, preflight.sign_off_items) agree. Whatever marks are written are the marks read back, on
the current habit list and on the old 14-habit one; and a mark pasted or quoted anywhere else in the body (a bullet, a
`>` quote, a code block with its own Preflight heading, a pasted sign-off box) never adds a mark or a sign-off line."""
import random
import sys
from typing import Dict, List, Tuple

from prop import PLAIN, reason, run, words

from kit import marks, preflight

NEW_HABITS = [name for name, _ in preflight.HABITS]
OLD_HABITS = ["Design first", "Every correction becomes a check", "Feature proof with evidence", "Peer review (fresh session)",
              "Doors", "No comments", "Clean up old patterns", "Property tests where useful",
              "Formal model for hard state machines", "Reusable verify driver", "Ban what is easy to misuse",
              "Keep written rules thin", "Plan first", "Script the chore"]
Mark = Tuple[str, str]


def some_marks(rng: random.Random, habits: List[str]) -> Dict[str, Mark]:
    decided = {}
    for habit in habits:
        if rng.random() < 0.85:
            status = rng.choice(preflight.STATUSES)
            text = reason(rng) if status != "applied" or rng.random() < 0.5 else ""
            if text and rng.random() < 0.3:
                text = rng.choice([marks.KIT, preflight.PENDING_PREFIX]) + text
            decided[preflight.norm(habit)] = (status, text)
    return decided


def expected(habits: List[str], decided: Dict[str, Mark]) -> Dict[str, Mark]:
    legacy = len(preflight.unique_habits(habits)) != len(habits)
    found = {}
    for key, (status, text) in decided.items():
        text = " ".join(text.split())
        if legacy and status == preflight.NOT_USED:
            status, text = "skipped", (text + " (not used)").strip()
        found[key] = (status, text)
    return found


def pasted(rng: random.Random, habits: List[str]) -> List[str]:
    habit = rng.choice(habits)
    status = rng.choice(["skipped", "waived"])
    return rng.choice([
        ["- %s: %s: pasted %s" % (habit, status, rng.choice(PLAIN))],
        ["  * \u2b1c %s: %s: indented paste" % (habit, status)],
        ["> - %s: %s: quoted" % (habit, status)],
        ["```", preflight.SECTION, "", "- %s: %s: in a code block" % (habit, status), "```"],
        ["~~~", preflight.SECTION, "- %s: %s: in a tilde fence" % (habit, status), "~~~"],
        [preflight.SIGN_OFF_MARKER, "### Sign-off box", "- [ ] %s: %s: pasted box" % (habit, status)],
        ["- [x] %s: applied" % habit, "- [ ] %s: %s: checkbox" % (habit, status)],
    ])


def text_around(rng: random.Random, habits: List[str]) -> List[str]:
    lines = []
    for _ in range(rng.randint(0, 3)):
        lines += [words(rng, 1, 10, tricky=False)] if rng.random() < 0.5 else pasted(rng, habits)
        lines.append("")
    return lines


def sign_off(body: str, habits: List[str]) -> List[Tuple[str, str]]:
    return preflight.sign_off_items(body, habits, [], [])


def check(rng: random.Random) -> None:
    habits = rng.choice([NEW_HABITS, OLD_HABITS])
    decided = some_marks(rng, habits)
    before, after = text_around(rng, habits), text_around(rng, habits)
    section = marks.section(habits, decided, ["Clean up old patterns: this PR removes no lines"] if rng.random() < 0.5 else [])
    body = "\n".join(["summary line", ""] + before + section.splitlines() + ([""] + after if after else [])) + "\n"
    want = expected(habits, decided)
    assert preflight.parse_marks(body) == want, "read back %r, wrote %r" % (preflight.parse_marks(body), want)
    clean_body = "\n".join(["summary line", ""] + section.splitlines()) + "\n"
    assert sign_off(body, habits) == sign_off(clean_body, habits), "pasted text added sign-off lines: %r" % sign_off(body, habits)
    assert all(preflight.norm(text.split(":", 1)[0]) not in preflight.NO_ROW_HABITS for _, text in sign_off(body, habits))
    kit_marks = {preflight.norm(h): (rng.choice(["applied", preflight.NOT_USED, "skipped"]), marks.KIT + words(rng, 1, 3, tricky=False))
                 for h in rng.sample(habits, rng.randint(0, 4))}
    rewritten = marks.rewrite_body(body, habits, kit_marks, [])
    read = preflight.parse_marks(rewritten)
    for key, mark in expected(habits, kit_marks).items():
        assert read.get(key) == mark, "the kit wrote %r for %s, read %r" % (mark, key, read.get(key))
    assert rewritten.startswith("\n".join(["summary line", ""] + before)), "text before the list changed"
    assert ("\n".join(after).strip() in rewritten) if after else True, "text after the list changed"
    assert marks.rewrite_body(rewritten, habits, kit_marks, []) == rewritten, "a second rewrite changed the body"


if __name__ == "__main__":
    sys.exit(run("pr body marks", "tests/props/pr_body_marks.py", check))
