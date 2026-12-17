"""Proof: an agent opens a PR, the kit sets the marks it can prove, the agent types over one, and the Runner writes it
back and keeps the sign-off box in step with the body. Drives the real kit.pyz against the sandbox's fake GitHub and
writes what a user would see to $KIT_EVIDENCE_DIR/scripted-marks.log."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import Sandbox

from kit import preflight

JUDGMENT = ["Every correction becomes a check: applied: covered by test_marks", "Clean up old patterns: applied: nothing old",
            "Ban what is easy to misuse: applied: nothing to ban", "Script the chore: applied: no chore",
            "Feature proof with evidence: skipped: no feature row in this sandbox"]


def section(body: str) -> str:
    return body[body.index(preflight.SECTION):]


def main() -> int:
    out_dir = os.environ.get("KIT_EVIDENCE_DIR") or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    log = []
    ok = False
    sb = Sandbox(extra_settings="option no-comments on\n")
    try:
        sb.branch("helper")
        sb.commit({"app/util.py": "X = 1\n", "docs/plans/helper.md": "# Helper\n\nAdd a helper.\n"}, "Add a helper")
        log += ["$ kit marks", sb.kit_run(["marks"], sb.agent, "agent").stdout]
        number = sb.open_pr("Add a helper", marks=JUDGMENT + ["Peer review (fresh session): applied: I checked it myself"])
        gh = sb.fake("agent")
        log += ["$ kit pr  (the agent marked Peer review applied itself; the kit overruled it)", section(gh.get_pr("org/app", number)["body"])]
        sb.poll()
        typed = gh.get_pr("org/app", number)["body"]
        typed = typed.replace("Formal model for hard state machines: not used", "Formal model for hard state machines: applied")
        typed = typed.replace("Script the chore: applied: no chore", "Script the chore: skipped: nothing to script")
        gh.update_pr("org/app", number, body=typed)
        log += ["agent edits the body: Formal model -> applied (a kit line), Script the chore -> skipped (a judgment line)", ""]
        sb.poll()
        body = gh.get_pr("org/app", number)["body"]
        box = gh.find_comment("org/app", number, preflight.SIGN_OFF_MARKER)["body"]
        log += ["$ kit runner poll  (no new commit)", section(body), "sign-off box:", box]
        ok = ("Formal model for hard state machines: not used" in body and "Plan and design first: applied: kit: plan" in body
              and "- [ ] Script the chore: skipped: nothing to script" in box and "Formal model" not in box)
        log.append("RESULT: %s" % ("works" if ok else "FAILS"))
    finally:
        sb.cleanup()
    with open(os.path.join(out_dir, "scripted-marks.log"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(log) + "\n")
    print("\n".join(log))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
