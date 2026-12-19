"""Proof: an agent opens a PR, the kit sets the marks it can prove, the agent types over one, and the Runner writes it
back and keeps the sign-off box in step with the body. Runs on the verify driver; writes
$KIT_EVIDENCE_DIR/scripted-marks.log."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from verify import Drive

from kit import preflight

NAME = "scripted-marks"
SANDBOX = {"extra_settings": "option no-comments on\n"}
JUDGMENT = ["Every correction becomes a check: applied: covered by test_marks", "Clean up old patterns: applied: nothing old",
            "Ban what is easy to misuse: applied: nothing to ban", "Script the chore: applied: no chore",
            "Feature proof with evidence: skipped: no feature row in this sandbox"]


def section(body: str) -> str:
    return body[body.index(preflight.SECTION):]


def scenario(drive: Drive) -> bool:
    drive.branch("helper", {"app/util.py": "X = 1\n", "docs/plans/helper.md": "# Helper\n\nAdd a helper.\n"}, "Add a helper")
    drive.kit(["marks"], log=True)
    number = drive.open_pr("Add a helper", marks=JUDGMENT + ["Peer review (fresh session): applied: I checked it myself"])
    drive.say("$ kit pr  (the agent marked Peer review applied itself; the kit overruled it)", section(drive.body(number)))
    drive.poll()
    typed = drive.body(number)
    typed = typed.replace("Formal model for hard state machines: not used", "Formal model for hard state machines: applied")
    typed = typed.replace("Script the chore: applied: no chore", "Script the chore: skipped: nothing to script")
    drive.gh().update_pr("org/app", number, body=typed)
    drive.say("agent edits the body: Formal model -> applied (a kit line), Script the chore -> skipped (a judgment line)", "")
    drive.poll()
    body = drive.body(number)
    box = drive.comment(number, preflight.SIGN_OFF_MARKER)
    drive.say("$ kit runner poll  (no new commit)", section(body), "sign-off box:", box)
    return ("Formal model for hard state machines: not used" in body and "Plan and design first: applied: kit: plan" in body
            and "- [ ] Script the chore: skipped: nothing to script" in box and "Formal model" not in box)


if __name__ == "__main__":
    sys.exit(Drive.main(NAME, scenario, **SANDBOX))
