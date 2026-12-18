"""Proof: a PR that fixes a bug and changes the test that catches it. The Runner runs that test on main's code and on
the PR, and writes the habit 2 mark from what it saw. Writes $KIT_EVIDENCE_DIR/fix-proof.log."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import Sandbox

from kit import marks, preflight

ROW = 'fix-proof  checks  run="sh {file}"  files=tests/check_*.sh\n'
JUDGMENT = ["Clean up old patterns: applied: none", "Ban what is easy to misuse: applied: n/a", "Script the chore: applied: n/a",
            "Feature proof with evidence: skipped: no feature row in this sandbox", "No comments: applied: none",
            "Plan and design first: applied: one-line fix", "Every correction becomes a check: applied: trust me"]


def main() -> int:
    out_dir = os.environ.get("KIT_EVIDENCE_DIR") or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    log = ["main: app/main.py prints 'hello'; tests/check_hello.sh greps for it", "kit-settings on main: " + ROW.strip(), ""]
    sb = Sandbox(extra_settings=ROW, extra_files={"tests/check_hello.sh": "python3 app/main.py | grep -q hello\n"})
    try:
        gh = sb.fake("agent")
        sb.branch("fix")
        sb.commit({"app/main.py": "print('hi')\n", "tests/check_hello.sh": "python3 app/main.py | grep -q hi\n"}, "Say hi")
        number = sb.open_pr("Say hi", marks=JUDGMENT)
        before = preflight.parse_marks(gh.get_pr("org/app", number)["body"])[marks.CORRECTION]
        log += ["PR changes app/main.py to print 'hi' and the check to grep for 'hi'; the agent wrote \"applied: trust me\"",
                "$ kit pr   ->  Every correction becomes a check: %s: %s" % before]
        sb.poll()
        after = preflight.parse_marks(gh.get_pr("org/app", number)["body"])[marks.CORRECTION]
        log.append("$ kit runner poll   ->  Every correction becomes a check: %s: %s" % after)
        sb.branch("tidy")
        sb.commit({"tests/check_hello.sh": "python3 app/main.py | grep -q hel\n"}, "Loosen the check")
        other = sb.open_pr("Loosen the check", marks=JUDGMENT)
        sb.poll()
        loose = preflight.parse_marks(gh.get_pr("org/app", other)["body"])[marks.CORRECTION]
        log += ["", "second PR only loosens the check (it passes on main too)",
                "$ kit runner poll   ->  Every correction becomes a check: %s: %s" % loose]
        ok = after[0] == "applied" and loose[0] == "not used"
        log.append("RESULT: %s" % ("works" if ok else "FAILS"))
    finally:
        sb.cleanup()
    with open(os.path.join(out_dir, "fix-proof.log"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(log) + "\n")
    print("\n".join(log))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
