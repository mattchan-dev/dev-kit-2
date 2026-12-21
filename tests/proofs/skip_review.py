"""Proof for "skip review": with `skip-review in=app/experiments/` on main and a trusted stand-in reviewer that always asks
for changes with a blocker, a PR that changes only that folder gets no peer review, nothing is open for the agent, and it
merges on the Owner's approval; a PR that also changes a file outside it, or one the Owner asks to have reviewed with a
`request-review` comment, is reviewed and held by the blocker.
Writes $KIT_EVIDENCE_DIR/skip-review.log."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import Sandbox
from test_doors_review import FAKE_REVIEWER

from kit import review, tofix


def main() -> int:
    out_dir = os.environ.get("KIT_EVIDENCE_DIR") or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    handle_fd, tool = tempfile.mkstemp(prefix="kit-proof-skip-reviewer-", suffix=".sh")
    with os.fdopen(handle_fd, "w") as handle:
        handle.write(FAKE_REVIEWER)
    with open(tool + ".env", "w") as handle:
        handle.write("FAKE_SESSION='fresh-9'\nFAKE_NOTE='\\nBLOCKER: rename it'\nFAKE_VERDICT='changes'\n")
    settings = ('reviewer  test  run="sh %s"  session=json:session_id  trusted=yes\nskip-review  in=app/experiments/\n' % tool)
    sb = Sandbox(extra_settings=settings)
    log, checks = ["== kit-settings rows on main", settings.replace(tool, "<stand-in reviewer: BLOCKER + VERDICT: changes>")], []

    def pr(files, title):
        sb.branch(title.lower().replace(" ", "-"))
        sb.commit(files, title)
        return sb.open_pr(title)

    def comment(number, marker):
        found = sb.fake("x").find_comment("org/app", number, marker)
        return found["body"] if found else "(none)"
    try:
        out = sb.kit_run(["peer-review", "--test", "test", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]").stdout
        checks.append(("the stand-in reviewer is trusted on this host", "PASS test" in out, out.strip()[-40:]))
        number = pr({"app/experiments/arm-try-1/README.md": "# Arm try 1\n"}, "Add an arm experiment")
        polled = sb.poll()
        said, owed = comment(number, review.MARKER), comment(number, tofix.MARKER)
        body = sb.fake("x").get_pr("org/app", number)["body"]
        mark = next((l for l in body.splitlines() if "Peer review" in l), "(none)")
        sb.approve(number)
        merged = sb.poll()["merged"]
        log += ["== PR #%d changes only app/experiments/arm-try-1/README.md" % number, "== review comment", said,
                "== To fix", owed, "== Peer review mark in the PR body", mark, "== merged after the Owner's approval: %s" % merged]
        checks += [("the full check passed", polled.get("checked") == [{"pr": number, "ok": True}], polled.get("checked")),
                   ("no review ran and the comment says why", "Not run: every changed file is under app/experiments/" in said, said[:80]),
                   ("nothing is open for the agent", tofix.open_count(owed) == 0, tofix.open_count(owed)),
                   ("the kit marks Peer review not used", "not used" in mark, mark),
                   ("it merged on the Owner's approval", number in merged, merged)]

        mixed = pr({"app/experiments/arm-try-2/README.md": "# Arm try 2\n", "app/util.py": "X = 1\n"}, "Add a try and a helper")
        sb.poll()
        sb.approve(mixed)
        merged = sb.poll()["merged"]
        owed = comment(mixed, tofix.MARKER)
        log += ["== PR #%d also changes app/util.py" % mixed, "== To fix", owed, "== merged after the Owner's approval: %s" % merged]
        checks += [("a PR with a file outside the folder is reviewed", "**blocker**" in owed, "**blocker**" in owed),
                   ("and its trusted blocker holds the merge", mixed not in merged, merged)]

        asked = pr({"app/experiments/arm-try-3/README.md": "# Arm try 3\n"}, "Add a third try")
        sb.poll()
        sb.fake("owner").add_comment("org/app", asked, "request-review")
        sb.poll()
        said, owed = comment(asked, review.MARKER), comment(asked, tofix.MARKER)
        sb.approve(asked)
        merged = sb.poll()["merged"]
        log += ["== PR #%d changes only app/experiments/, and the Owner comments `request-review`" % asked, "== review comment", said,
                "== To fix", owed, "== merged after the Owner's approval: %s" % merged]
        checks += [("the Owner's request-review brings the review back", "Not run" not in said and "**blocker**" in owed, said[:80]),
                   ("and that review's blocker holds the merge", asked not in merged, merged)]
    finally:
        sb.cleanup()
        for path in (tool, tool + ".env"):
            if os.path.exists(path):
                os.unlink(path)
    report = ["%s  %s (saw %s)" % ("ok  " if ok else "FAIL", label, seen) for label, ok, seen in checks]
    ok = bool(checks) and all(c[1] for c in checks)
    log += ["== checks"] + report + ["RESULT: %s" % ("works" if ok else "FAILS")]
    with open(os.path.join(out_dir, "skip-review.log"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(log) + "\n")
    print("\n".join(report))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
