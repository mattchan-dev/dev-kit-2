"""Proof: the merge gate. A trusted reviewer approves but raises a blocker; the Owner approves and the Runner still
holds the merge; the Owner ticks the blocker and the PR merges. Writes $KIT_EVIDENCE_DIR/merge-gate.log."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import Sandbox
from test_doors_review import FAKE_REVIEWER

from kit import tofix


def main() -> int:
    out_dir = os.environ.get("KIT_EVIDENCE_DIR") or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    handle_fd, tool = tempfile.mkstemp(prefix="kit-proof-reviewer-", suffix=".sh")
    with os.fdopen(handle_fd, "w") as handle:
        handle.write(FAKE_REVIEWER)
    with open(tool + ".env", "w") as handle:
        handle.write("FAKE_SESSION='fresh-2'\nFAKE_NOTE='\\nBLOCKER: handle an empty list'\n")
    sb = Sandbox(extra_settings='reviewer  claude  run="sh %s"  session=json:session_id  trusted=yes\n' % tool)
    log = []
    ok = False
    try:
        sb.kit_run(["peer-review", "--test", "claude", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]")
        sb.branch("helper")
        sb.commit({"app/util.py": "X = 1\n"}, "Add a helper")
        number = sb.open_pr("Add a helper")
        gh = sb.fake("x")
        sb.poll()
        sb.approve(number)
        held = sb.poll()
        body = gh.find_comment("org/app", number, tofix.MARKER)
        log += ["== the reviewer approved with a blocker; the Owner approved", body["body"],
                "$ kit runner poll  ->  merged: %s; waiting: %s" % (held["merged"], json.dumps(held.get("waiting")))]
        ident = [line.split("`")[1] for line in body["body"].splitlines() if "**blocker**" in line][0]
        sb.fake("owner").edit_comment(body["id"], body["body"].replace("- [ ] `%s`" % ident, "- [x] `%s`" % ident))
        done = sb.poll()
        log += ["", "== the Owner ticked `%s`" % ident, "$ kit runner poll  ->  merged: %s" % done["merged"]]
        ok = number not in held["merged"] and number in done["merged"]
        log.append("RESULT: %s" % ("works" if ok else "FAILS"))
    finally:
        sb.cleanup()
        for path in (tool, tool + ".env"):
            if os.path.exists(path):
                os.unlink(path)
    with open(os.path.join(out_dir, "merge-gate.log"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(log) + "\n")
    print("\n".join(log))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
