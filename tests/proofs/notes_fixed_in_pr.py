"""Proof: reviewer notes are fixed in the PR that raised them and nothing files them later. A review comes back with
only a note: the To fix list shows it as owed, so the agent is woken. The agent fixes it and pushes once more (the
tidy-up push). The review of that push raises another note: the list shows it as not owed and the open count is 0, so
the loop ends. The Owner approves, the PR merges, and the nightly run opens no PR for leftover notes.
Writes $KIT_EVIDENCE_DIR/notes-fixed-in-pr.log."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import Sandbox, git
from test_doors_review import FAKE_REVIEWER

from kit import tofix


def main() -> int:
    out_dir = os.environ.get("KIT_EVIDENCE_DIR") or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    handle_fd, tool = tempfile.mkstemp(prefix="kit-proof-reviewer-", suffix=".sh")
    with os.fdopen(handle_fd, "w") as handle:
        handle.write(FAKE_REVIEWER)

    def reviewer_says(session: str, note: str) -> None:
        with open(tool + ".env", "w") as handle:
            handle.write("FAKE_SESSION='%s'\nFAKE_VERDICT='approve'\nFAKE_NOTE='\\nNOTE: %s'\n" % (session, note))

    reviewer_says("fresh-1", "say in the docstring what an empty list returns")
    sb = Sandbox(extra_settings='reviewer  claude  run="sh %s"  session=json:session_id  trusted=yes\n' % tool)
    log = []
    ok = False
    try:
        sb.kit_run(["peer-review", "--test", "claude", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]")
        sb.branch("helper")
        sb.commit({"app/util.py": "def first(items):\n    return items[0] if items else None\n"}, "Add a helper")
        number = sb.open_pr("Add a helper")
        gh = sb.fake("x")

        def to_fix() -> str:
            return gh.find_comment("org/app", number, tofix.MARKER)["body"]

        sb.poll()
        first = to_fix()
        log += ["== round 1: the review has only a note, and the agent owes it", first]
        note = tofix.open_ids(first)
        sb.commit({"app/util.py": 'def first(items):\n    """The first item, or None for an empty list."""\n    return items[0] if items else None\n'},
                  "Say what an empty list returns")
        sb.kit_run(["overview", "confirm", "app", "--no-change", "a docstring only"], sb.agent, "agent")
        git(["add", "-A"], sb.agent)
        git(["commit", "-qm", "confirm overview"], sb.agent)
        fixed = git(["rev-parse", "--short", "HEAD~1"], sb.agent).strip()
        log += ["$ kit answer %s \"fixed in %s\"" % (note[0] if note else "?", fixed),
                sb.kit_run(["answer", note[0], "fixed in %s" % fixed], sb.agent, "agent").stdout if note else "(no open note)"]
        reviewer_says("fresh-2", "the docstring could name the return type")
        sb.kit_run(["pr", "--session", "test:session-1"], sb.agent, "agent")
        sb.poll()
        second = to_fix()
        log += ["== round 2, after the tidy-up push: a new note is shown, and nobody owes it", second]
        sb.approve(number)
        merged = sb.poll().get("merged")
        log += ["== the Owner approves", "merged: %s" % merged, ""]
        out = sb.kit_run(["runner", "nightly", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]").stdout
        nightly = json.loads([line for line in out.splitlines() if line.startswith("{")][-1])
        open_prs = [pr["title"] for pr in gh.list_open_prs("org/app") if "note" in pr["title"].lower()]
        tickets = [name for name in git(["ls-tree", "-r", "--name-only", "main", "docs/backlog"], sb.base).split() if "note" in name]
        log += ["== the nightly run after the merge", nightly.get("line", ""), "open PRs about notes: %s" % (open_prs or "none"),
                "note tickets on main: %s" % (tickets or "none"), ""]
        ok = (len(note) == 1 and tofix.open_count(first) == 1 and "_not owed" not in first
              and "the docstring could name the return type — _not owed: %s_" % tofix.SPARE_TIDIED in second
              and tofix.open_count(second) == 0 and tofix.open_ids(second) == []
              and merged == [number] and nightly["ok"] and "notes_pr" not in nightly and not open_prs and not tickets)
        log.append("RESULT: %s" % ("works" if ok else "FAILS"))
    finally:
        sb.cleanup()
        for path in (tool, tool + ".env"):
            if os.path.exists(path):
                os.unlink(path)
    with open(os.path.join(out_dir, "notes-fixed-in-pr.log"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(log) + "\n")
    print("\n".join(log))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
