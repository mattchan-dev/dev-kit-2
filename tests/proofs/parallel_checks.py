"""Proof: parallel full checks. Two open PRs, each with a 3-second test check, polled on a host with 2 heavy slots
(their checks overlap) and on a host with 1 (one after the other). Writes $KIT_EVIDENCE_DIR/parallel-checks.log and
parallel-checks.json."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from test_parallel_runner import overlapped, two_prs_polled


def main() -> int:
    out_dir = os.environ.get("KIT_EVIDENCE_DIR") or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    log, timings, ok = [], {}, True
    for slots, want_overlap in ((2, True), (1, False)):
        spans, polls, sb = two_prs_polled(slots)
        sb.cleanup()
        zero = min(start for start, _ in spans.values())
        timings[str(slots)] = {name: [round(start - zero, 2), round(end - zero, 2)] for name, (start, end) in sorted(spans.items())}
        seen = overlapped(spans)
        checked = sorted(c["pr"] for c in polls[0]["checked"])
        good = seen == want_overlap and len(checked) == 2 and polls[1]["checked"] == []
        ok = ok and good
        log += ["== host with %d heavy slot%s: `kit runner poll` (reported %s at once)" % (slots, "" if slots == 1 else "s", polls[0].get("at_once")),
                "PRs checked: %s; checked again on the next poll: %s" % (checked, polls[1]["checked"])]
        log += ["  %-6s check ran from %5.2fs to %5.2fs" % (name, start, end) for name, (start, end) in timings[str(slots)].items()]
        log += ["  %s (%s)" % ("checks overlapped" if seen else "checks ran one after the other", "as expected" if good else "NOT as expected"), ""]
    log.append("RESULT: %s" % ("works" if ok else "FAILS"))
    with open(os.path.join(out_dir, "parallel-checks.log"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(log) + "\n")
    with open(os.path.join(out_dir, "parallel-checks.json"), "w", encoding="utf-8") as handle:
        json.dump({"seconds_from_first_start": timings}, handle, indent=1)
    print("\n".join(log))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
