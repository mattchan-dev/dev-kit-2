"""Proof for "review guide suggestions": after three merged PRs with reviewer findings, the nightly run opens one
issue with a checkbox per suggested guide point, main stays as it was, and once the Owner ticks a point the next
nightly opens a Gatekeeper PR that adds it to the guide without naming any PR. A sandbox with a fake GitHub, a real
Runner and a stand-in reviewer. Writes $KIT_EVIDENCE_DIR/review-guide-suggestions.log."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import Sandbox, git
from test_review_guide_suggestions import CITES, GUIDE, LESSON_REVIEWER, POINT

from kit import lessons


def main() -> int:
    out_dir = os.environ.get("KIT_EVIDENCE_DIR") or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    handle_fd, tool = tempfile.mkstemp(prefix="kit-proof-lesson-reviewer-", suffix=".sh")
    with os.fdopen(handle_fd, "w") as handle:
        handle.write(LESSON_REVIEWER.replace("$POINT", POINT).replace("CITES", CITES))
    settings = 'reviewer  claude  run="sh %s"  session=json:session_id  trusted=no\noption  review-guide  docs/REVIEW.md\n' % tool
    sb = Sandbox(extra_settings=settings, extra_files={"docs/REVIEW.md": GUIDE})
    log, checks = ["== kit-settings on main", settings.replace(tool, "<stand-in reviewer>"), "== docs/REVIEW.md on main", GUIDE], []

    def nightly():
        out = sb.kit_run(["runner", "nightly", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]").stdout
        return json.loads([l for l in out.splitlines() if l.startswith("{")][-1])

    try:
        sb.kit_run(["peer-review", "--test", "claude", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]")
        merged = []
        for name in ("one", "two", "three"):
            sb.branch(name)
            sb.commit({"app/%s.py" % name: "X = 1\n"}, "Add %s" % name)
            number = sb.open_pr("Add %s" % name)
            sb.poll()
            sb.approve(number)
            merged += sb.poll().get("merged") or []
        log += ["== merged PRs, each with three should-fix findings", str(merged)]
        main_before = sb.main_tip()
        if len(merged) != 3:
            raise RuntimeError("expected three reviewed fixture merges, got %s" % merged)
        first = nightly()
        gh = sb.fake("owner")
        issue = gh.find_issue("org/app", None, ["kit-gatekeeper[bot]"], label=lessons.LABEL)
        comment = gh.find_comment("org/app", issue, lessons.MARKER) if issue else None
        body = comment["body"] if comment else "(none)"
        sid = lessons.suggestion_id(POINT)
        log += ["== nightly", first.get("guide_line", ""), "== issue #%s %s" % (issue, lessons.ISSUE_TITLE), body]
        checks += [("three merges gave enough lessons for one suggestions run", len(merged) == 3, merged),
                   ("the issue lists the point as an open checkbox", "- [ ] `%s` %s" % (sid, POINT) in body, sid),
                   ("suggesting changes nothing on main", sb.main_tip() == main_before, sb.main_tip()[:8])]

        gh.edit_comment(comment["id"], body.replace("- [ ] `%s`" % sid, "- [x] `%s`" % sid))
        second = nightly()
        checks.append(("the unchanged second night skipped the suite", second.get("skipped"), second["line"]))
        pr = sb.fake("x").find_pr("org/app", lessons.BRANCH)
        text = git(["show", "%s:docs/REVIEW.md" % pr["head_sha"]], sb.base) if pr else "(none)"
        log += ["== Owner ticks the point; next nightly", second.get("guide_line", ""),
                "== Gatekeeper PR %s" % ("#%d %s (branch %s)" % (pr["number"], pr["title"], lessons.BRANCH) if pr else "(none)"),
                "== docs/REVIEW.md in that PR", text]
        checks += [("the tick opened a Gatekeeper PR that adds the point", POINT in text, bool(pr)),
                   ("the guide names no PR", "PRs 1, 2" not in text, "PRs" in text),
                   ("main's guide is unchanged until that PR merges", git(["show", "main:docs/REVIEW.md"], sb.base) == GUIDE.strip(), "")]
    finally:
        sb.cleanup()
        for suffix in ("", ".lessons", ".guide", ".rejected", ".fail", ".reword"):
            if os.path.exists(tool + suffix):
                os.unlink(tool + suffix)
    report = ["%s  %s (saw %s)" % ("ok  " if ok else "FAIL", label, seen) for label, ok, seen in checks]
    ok = bool(checks) and all(c[1] for c in checks)
    log += ["== checks"] + report + ["RESULT: %s" % ("works" if ok else "FAILS")]
    with open(os.path.join(out_dir, "review-guide-suggestions.log"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(log) + "\n")
    print("\n".join(report))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
