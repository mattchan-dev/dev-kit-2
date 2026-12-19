"""Proof for "reviewer agreement": a trusted reviewer blocks a PR; the agent declines the blocker with a reason, the
reviewer re-reviews the same head on its own and accepts, and the PR merges with the Owner's approval. On a second PR
the reviewer keeps asking for changes with no blocker to answer, and the Owner overrides the whole review for that
head with a tick and an `owner-override:` reason. A sandbox with a fake GitHub, a real Runner and a stand-in reviewer.
Writes $KIT_EVIDENCE_DIR/reviewer-agreement.log."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import Sandbox
from test_doors_review import FAKE_REVIEWER

from kit import preflight, runner, tofix


def says(tool: str, verdict: str, note: str) -> None:
    with open(tool + ".env", "w") as handle:
        handle.write("FAKE_SESSION='fresh-%s'\nFAKE_VERDICT='%s'\nFAKE_NOTE='%s'\n" % (abs(hash(note)) % 1000, verdict, note))


def main() -> int:
    out_dir = os.environ.get("KIT_EVIDENCE_DIR") or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    handle_fd, tool = tempfile.mkstemp(prefix="kit-proof-reviewer-", suffix=".sh")
    with os.fdopen(handle_fd, "w") as handle:
        handle.write(FAKE_REVIEWER)
    sb = Sandbox(extra_settings='reviewer  claude  run="sh %s"  session=json:session_id  trusted=yes\noption  answer-quiet-seconds  0\n' % tool)
    log, checks = [], []
    try:
        sb.kit_run(["peer-review", "--test", "claude", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]")
        gh = sb.fake("x")

        def to_fix(number: int) -> str:
            return gh.find_comment("org/app", number, tofix.MARKER)["body"]

        says(tool, "changes", "\\nBLOCKER: rename the helper")
        sb.branch("helper")
        sb.commit({"app/util.py": "def first(items):\n    return items[0]\n"}, "Add a helper")
        first = sb.open_pr("Add a helper")
        sb.poll()
        body = to_fix(first)
        log += ["== PR #%d: the reviewer blocks" % first, body]
        blocker = [line.split("`")[1] for line in body.splitlines() if "**blocker**" in line][0]
        says(tool, "changes", "\\nBLOCKER: rename the helper\\nACCEPT: %s" % blocker)
        answer = sb.kit_run(["answer", blocker, "won't fix: the name is part of the public API"], sb.agent, "agent").stdout
        log += ["$ kit answer %s \"won't fix: the name is part of the public API\"" % blocker, answer]
        sb.poll()
        body = to_fix(first)
        log += ["== the reviewer re-reviewed the same head and accepted", body]
        sb.approve(first)
        merged = sb.poll().get("merged")
        checks += [("the reviewer accepts a declined blocker on the same head", "_reviewer accepted (claude)_" in body, "accepted note"),
                   ("the accepted blocker no longer holds the merge, nor does the changes verdict", merged == [first], merged)]

        says(tool, "changes", "")
        sb.branch("second")
        sb.commit({"app/two.py": "TWO = 2\n"}, "Add two")
        second = sb.open_pr("Add two")
        sb.poll()
        sb.approve(second)
        held = sb.poll().get("merged")
        owner = sb.fake("owner")
        box = owner.find_comment("org/app", second, preflight.SIGN_OFF_MARKER)
        line = runner.override_line(owner.get_pr("org/app", second)["head_sha"])
        log += ["== PR #%d: changes with nothing to answer; the sign-off box" % second, box["body"]]
        owner.edit_comment(box["id"], box["body"].replace("- [ ] " + line, "- [x] " + line))
        owner.add_comment("org/app", second, "owner-override: the reviewer keeps asking for changes it does not name")
        done = sb.poll().get("merged")
        said = [c["body"] for c in gh.list_comments("org/app", second) if "peer review override" in c["body"]]
        log += ["== after the Owner's tick and reason"] + said
        checks += [("a changes verdict with nothing to answer holds the merge", held == [], held),
                   ("the sign-off box offers the override for this head", "- [ ] " + line in box["body"], line),
                   ("the Owner's tick and reason merge it, and the PR says so", done == [second] and bool(said), done)]
    finally:
        sb.cleanup()
        for path in (tool, tool + ".env"):
            if os.path.exists(path):
                os.unlink(path)
    report = ["%s  %s (saw %s)" % ("ok  " if ok else "FAIL", label, seen) for label, ok, seen in checks]
    ok = bool(checks) and all(c[1] for c in checks)
    log += ["== checks"] + report + ["RESULT: %s" % ("works" if ok else "FAILS")]
    with open(os.path.join(out_dir, "reviewer-agreement.log"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(log) + "\n")
    print("\n".join(report))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
