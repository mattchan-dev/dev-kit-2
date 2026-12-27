"""Proof: the merge gate. A trusted reviewer approves but raises a blocker; the Owner approves and the Runner still
holds the merge; the Owner ticks the blocker and the PR merges. Runs on the verify driver; writes
$KIT_EVIDENCE_DIR/merge-gate.log."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from verify import Drive, GATEKEEPER

from kit import tofix

NAME = "merge-gate"
SANDBOX = {"reviewer": "FAKE_SESSION='fresh-2'\nFAKE_NOTE='\\nBLOCKER: handle an empty list'\n"}


def scenario(drive: Drive) -> bool:
    drive.trust_reviewer()
    drive.branch("helper", {"app/util.py": "X = 1\n"}, "Add a helper")
    number = drive.open_pr("Add a helper")
    drive.poll()
    drive.sb.approve(number)

    def merge_ready():
        result = drive.kit(["runner", "merge-ready", "--all"], actor=GATEKEEPER, log=True)
        return json.loads(result.stdout.splitlines()[-1])

    held = merge_ready()
    found = drive.gh("x").find_comment("org/app", number, tofix.MARKER)
    drive.say("== the reviewer approved with a blocker; the Owner approved", found["body"],
              "merged: %s, waiting: %s" % (held["merged"], json.dumps(held.get("waiting"))))
    ident = [line.split("`")[1] for line in found["body"].splitlines() if "**blocker**" in line][0]
    drive.gh("owner").edit_comment(found["id"], found["body"].replace("- [ ] `%s`" % ident, "- [x] `%s`" % ident))
    drive.say("", "== the Owner ticked the blocker")
    done = merge_ready()
    return number not in held["merged"] and number in done["merged"]


if __name__ == "__main__":
    sys.exit(Drive.main(NAME, scenario, **SANDBOX))
