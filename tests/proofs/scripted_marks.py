"""Proof: an agent opens a PR, the kit sets the marks it can prove, the agent types over one, and the Runner writes it
back and keeps the sign-off box in step with the body. Runs on the verify driver; writes
$KIT_EVIDENCE_DIR/scripted-marks.log."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from verify import Drive

from kit import preflight

NAME = "scripted-marks"
SANDBOX = {"extra_files": {"docs/GLOSSARY.md": "# Glossary\n\n- helper\n"},
           "extra_settings": 'feature "helper" proof="grep -q X app/util.py"\nproperty "value" run="grep -q 1 app/util.py"\n'}


def section(body: str) -> str:
    return body[body.index(preflight.SECTION):]


def scenario(drive: Drive) -> bool:
    drive.branch("helper", {"app/util.py": "X = 1\n", "docs/plans/helper.md": "# Helper\n\nAdd a helper.\n"}, "Add a helper")
    drive.kit(["marks"], log=True)
    number = drive.open_pr("Add a helper", marks=[])
    preview = section(drive.body(number))
    drive.say("$ kit pr  (no author declarations)", preview)
    if "applied / skipped" in preview or "Script the chore" in preview:
        return False
    drive.kit(["pr", "--session", "test:session-1", "--feature", "helper", "--feature", "value"])
    if drive.poll()["checked"] != [{"pr": number, "ok": True}]:
        drive.say("Runner failed", drive.comment(number, "<!-- kit:status -->"))
        return False
    typed = drive.body(number)
    typed = typed.replace("Formal model for hard state machines: not used", "Formal model for hard state machines: applied")
    typed = typed.replace(preflight.SECTION + "\n\n", preflight.SECTION + "\n\n- Script the chore: skipped: nothing to script\n")
    drive.gh().update_pr("org/app", number, body=typed)
    drive.say("agent edits the body: Formal model -> applied (a kit line), Script the chore -> skipped (a judgment line)", "")
    drive.poll()
    body = drive.body(number)
    box = drive.comment(number, preflight.SIGN_OFF_MARKER)
    drive.say("$ kit runner poll  (no new commit)", section(body), "sign-off box:", box)
    return (body.count("Formal model for hard state machines:") == 1 and "Formal model for hard state machines: not used" in body
            and "Plan and design first: applied: kit: plan" in body
            and 'feature "helper" passed' in body and 'property "value"' in body
            and 'property row ran on this commit: value' in body
            and "- [ ] Script the chore: skipped: nothing to script" in box and "Formal model" not in box)


if __name__ == "__main__":
    sys.exit(Drive.main(NAME, scenario, **SANDBOX))
