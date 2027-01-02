"""Feature proof for "overview merges cleanly": two PRs that both change app/ and its overview text, run like an agent
would on a sandbox with a fake GitHub and a real Runner. The first merges; the second still merges cleanly and the
Runner certifies it with no new push. Saves the Runner's poll log, both PRs' status comments and the resulting
fingerprint lines to KIT_EVIDENCE_DIR."""
import json
import os
import sys

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TESTS)

from harness import Sandbox, git
from test_overview_notes import FILES, area_text, fingerprint_line, two_pr_scenario


def main() -> int:
    evidence = os.environ.get("KIT_EVIDENCE_DIR") or os.path.join(os.getcwd(), ".kit", "evidence")
    os.makedirs(evidence, exist_ok=True)
    sb = Sandbox(extra_files=FILES)
    try:
        sb.branch("combined-entry")
        path = "docs/overview/app.md"
        sb.commit({path: FILES[path] + "\n- `a.py` and `b.py` share a bullet.\n"}, "Combine two entries")
        check = sb.kit_run(["check", "--level", "quick-check"], sb.agent, "agent", check=False)
        warning = next((line for line in check.stdout.splitlines() if "one file name in backticks" in line), "")
        if check.returncode == 0 or "sort" not in warning or "blank line" not in warning:
            print(check.stdout, check.stderr)
            return 1
        result = two_pr_scenario(sb)
        text = area_text(sb)
        main_hash = git(["rev-parse", "main:app"], sb.base)
        merged = [n for poll in result["polls"] for n in poll.get("merged", [])]
        notes_left = git(["ls-tree", "-r", "--name-only", "main", "docs/overview.d"], sb.base)
        checks = [
            ("both PRs merged, first then second", merged == [result["first"], result["second"]], merged),
            ("the second PR's head did not change (no new push)", result["head_before"] == result["head_after"],
             "%s -> %s" % (result["head_before"][:10], result["head_after"][:10])),
            ("main's fingerprint line is the hash of main:app/", fingerprint_line(text) == "fingerprint: app/=" + main_hash,
             fingerprint_line(text)),
            ("both overview edits are on main", "says alpha." in text and "says beta." in text, "a.py and b.py bullets"),
            ("no notes left on main", notes_left == "", notes_left or "none"),
        ]
        log = ["# Runner poll log (three polls: both open, approve #%d, approve #%d)" % (result["first"], result["second"])]
        log += [json.dumps(poll, indent=1, sort_keys=True) for poll in result["polls"]]
        for number in (result["first"], result["second"]):
            comment = sb.fake("x").find_comment("org/app", number, "<!-- kit:status -->")
            log += ["", "# PR #%d status comment" % number, comment["body"] if comment else "(none)"]
        with open(os.path.join(evidence, "runner-log.txt"), "w") as handle:
            handle.write("\n".join(log) + "\n")
        lines = [l for l in text.split("\n") if l.startswith(("fingerprint:", "last-confirmed:"))]
        report = ["main:app/ hash            %s" % main_hash] + ["main:docs/overview/app.md  " + l for l in lines]
        report += ["", "main:docs/overview/app.md after both merges:", "", text, "", "checks:"]
        report += ["%s  %s (saw %s)" % ("ok  " if ok else "FAIL", label, seen) for label, ok, seen in checks]
        with open(os.path.join(evidence, "fingerprint-lines.txt"), "w") as handle:
            handle.write("\n".join(report) + "\n")
        with open(os.path.join(evidence, "journey.txt"), "w") as handle:
            handle.write("claim=The first warning covers all three overview rules.\n"
                         "action=Run kit check --level quick-check on a combined entry, then merge two valid PRs on fake GitHub.\n"
                         "observed=" + warning.strip() + "\n")
        with open(os.path.join(evidence, "observations.txt"), "w") as handle:
            handle.write(check.stdout + "\n" + "\n".join(report[-len(checks):]) + "\n")
        print("\n".join(report[-len(checks):]))
        return 0 if all(ok for _, ok, _ in checks) else 1
    finally:
        sb.cleanup()


if __name__ == "__main__":
    sys.exit(main())
