"""Proof: a PR that fixes a bug and changes the test that catches it. The Runner runs that test on main's code and on
the PR, and writes the habit 2 mark from what it saw. Runs on the verify driver; writes $KIT_EVIDENCE_DIR/fix-proof.log."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from verify import Drive

from kit import marks, preflight

NAME = "fix-proof"
ROW = 'fix-proof  checks  run="sh {file}"  files=tests/check_*.sh\n'
SANDBOX = {"extra_settings": ROW, "extra_files": {"tests/check_hello.sh": "python3 app/main.py | grep -q hello\n"}}
JUDGMENT = ["Clean up old patterns: applied: none", "Ban what is easy to misuse: applied: n/a", "Script the chore: applied: n/a",
            "Feature proof with evidence: skipped: no feature row in this sandbox", "No comments: applied: none",
            "Plan and design first: applied: one-line fix", "Every correction becomes a check: applied: trust me"]


def correction(drive: Drive, number: int):
    return preflight.parse_marks(drive.body(number))[marks.CORRECTION]


def scenario(drive: Drive) -> bool:
    drive.say("main: app/main.py prints 'hello'; tests/check_hello.sh greps for it", "kit-settings on main: " + ROW.strip(), "")
    drive.branch("fix", {"app/main.py": "print('hi')\n", "tests/check_hello.sh": "python3 app/main.py | grep -q hi\n"}, "Say hi")
    number = drive.open_pr("Say hi", marks=JUDGMENT)
    drive.say("PR changes app/main.py to print 'hi' and the check to grep for 'hi'; the agent wrote \"applied: trust me\"",
              "$ kit pr   ->  Every correction becomes a check: %s: %s" % correction(drive, number))
    drive.poll()
    after = correction(drive, number)
    drive.say("$ kit runner poll   ->  Every correction becomes a check: %s: %s" % after)
    drive.branch("tidy", {"tests/check_hello.sh": "python3 app/main.py | grep -q hel\n"}, "Loosen the check")
    other = drive.open_pr("Loosen the check", marks=JUDGMENT)
    drive.poll()
    loose = correction(drive, other)
    drive.say("", "second PR only loosens the check (it passes on main too)",
              "$ kit runner poll   ->  Every correction becomes a check: %s: %s" % loose)
    return after[0] == "applied" and loose[0] == "not used"


if __name__ == "__main__":
    sys.exit(Drive.main(NAME, scenario, **SANDBOX))
