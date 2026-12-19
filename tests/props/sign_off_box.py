"""Property row "sign-off box": however the PR body edits, the Owner's ticks, other people's edits, a pasted copy of the
box and the Runner's refreshes interleave (the body edits go to the fake GitHub, which the Runner reads it from), the PR has exactly one sign-off box (the Gatekeeper's), it lists exactly the
lines the body asks for now, and a line shows ticked only when the Owner's own edit ticked it and nobody changed it
since. Drives runner.post_sign_off against the file-backed fake GitHub."""
import json
import os
import random
import shutil
import sys
import tempfile
from typing import Dict, List

from prop import reason, run

from kit import github, marks, preflight, runner

REPO, NUMBER = "org/app", 1
OWNER, BOT, AGENT, STRANGER = "owner", "kit-gatekeeper[bot]", "agent", "stranger"
HABITS = [name for name, _ in preflight.HABITS]


def fake_github(folder: str) -> str:
    path = os.path.join(folder, "state.json")
    with open(path, "w") as handle:
        pr = {"repo": REPO, "number": NUMBER, "title": "t", "body": "", "author": AGENT, "head_ref": "b", "head_repo_path": folder,
              "head_sha": "", "base": "main", "state": "open", "labels": [], "created_at": 0.0}
        json.dump({"repos": {REPO: {"path": folder}}, "prs": [pr], "comments": [], "reviews": [], "issues": [], "pushes": {},
                   "next": NUMBER + 1}, handle)
    return path


def body_with(rng: random.Random) -> str:
    decided = {}
    for habit in HABITS:
        status = rng.choice(["applied", "applied", preflight.NOT_USED, "skipped", "waived"])
        decided[preflight.norm(habit)] = (status, "" if status == "applied" else rng.choice(["one", "two", "three"]) + " " + reason(rng)[:12])
    return "summary\n\n" + marks.section(HABITS, decided, []) + "\n"


def boxes(gh: github.FakeGitHub) -> List[Dict]:
    return [c for c in gh.list_comments(REPO, NUMBER) if github.starts_with_marker(c["body"], preflight.SIGN_OFF_MARKER)
            and github.same_login(c["author"], BOT)]


def check(rng: random.Random) -> None:
    folder = tempfile.mkdtemp(prefix="kit-prop-signoff-")
    try:
        state = fake_github(folder)
        gh = {who: github.FakeGitHub(state, who) for who in (OWNER, BOT, AGENT, STRANGER)}
        record = {"habits": HABITS, "sign_off": [["owner-file", "owner-only file changed: kit-settings"]], "pr_head": "h", "base": "b"}
        pr = {"number": NUMBER, "body": body_with(rng)}
        gh[AGENT].update_pr(REPO, NUMBER, body=pr["body"])
        owner_says: Dict[str, bool] = {}

        def refresh() -> None:
            runner.post_sign_off(gh[BOT], REPO, pr, record, OWNER)
            shown = {text for text in preflight.checkbox_lines(gh[BOT].find_comment(REPO, NUMBER, preflight.SIGN_OFF_MARKER, BOT)["body"])}
            for text in list(owner_says):
                if text not in shown:
                    del owner_says[text]

        refresh()
        for _ in range(rng.randint(1, 15)):
            event = rng.choice(["body", "tick", "tick", "refresh", "paste"])
            box = gh[BOT].find_comment(REPO, NUMBER, preflight.SIGN_OFF_MARKER, BOT)
            if event == "body":
                pr["body"] = body_with(rng)
                gh[AGENT].update_pr(REPO, NUMBER, body=pr["body"])
            elif event == "paste":
                gh[rng.choice([AGENT, STRANGER])].add_comment(REPO, NUMBER, box["body"].replace("- [ ]", "- [x]"))
            elif event == "refresh":
                refresh()
            else:
                lines = preflight.checkbox_lines(box["body"])
                if not lines:
                    continue
                text = rng.choice(sorted(lines))
                ticked = rng.random() < 0.7
                who = rng.choice([OWNER, OWNER, STRANGER, AGENT])
                new = box["body"].replace("- [%s] %s" % ("x" if lines[text] else " ", text), "- [%s] %s" % ("x" if ticked else " ", text), 1)
                if new != box["body"]:
                    gh[who].edit_comment(box["id"], new)
                    owner_says[text] = ticked and who == OWNER
        refresh()
        found = boxes(gh[BOT])
        assert len(found) == 1, "%d sign-off boxes" % len(found)
        shown = preflight.checkbox_lines(found[0]["body"])
        want = [text for _, text, _ in runner.sign_off_items(record, [], pr["body"])]
        assert sorted(shown) == sorted(want), "box lines %r, the body asks for %r" % (sorted(shown), sorted(want))
        assert {t for t, v in shown.items() if v} == {t for t, v in owner_says.items() if v}, \
            "ticked %r, the Owner ticked %r" % ({t for t, v in shown.items() if v}, owner_says)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(run("sign-off box", "tests/props/sign_off_box.py", check, default_runs=40))
