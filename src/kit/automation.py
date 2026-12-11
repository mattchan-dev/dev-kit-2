"""Release 4: stats, auto-merge per project, and the scheduled runs (nightly, release run, maintenance bots).

Auto-merge turns on for a project only while all four hold (and the Owner has not set `option auto-merge off`):
  1. protected main verified: the latest permission audit is clean and under two days old;
  2. at least `auto-merge-min-prs` (default 20) PRs merged with a pass certificate since the last revert or
     owner-override push (each one restarts the count);
  3. nothing went through a one-way door without the Owner's yes for that request;
  4. the project is compliant: its migration to-do list (kit-todo) is empty.
Even then owner-only-file changes, PRs with sign-off lines still open, and PRs without a counting peer review (when
trusted reviewers exist) wait for the Owner.

Scheduled runs open a PR or post a report; none merges anything.
"""
import calendar
import json
import os
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from kit import doors
from kit.settings import Settings, parse_rows

AUDIT_MAX_AGE_S = 2 * 86400
MIN_PRS = 20


def epoch(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return float(calendar.timegm(time.strptime(value[:19], "%Y-%m-%dT%H:%M:%S")))
        except ValueError:
            return 0.0
    return 0.0


def record_merge(state: Dict[str, Any], pr: Dict[str, Any], record: Dict[str, Any], auto: bool, now: Optional[float] = None) -> None:
    now = time.time() if now is None else now
    state.setdefault("merges", []).append({"pr": pr["number"], "at": now, "opened": epoch(pr.get("created_at")),
                                           "check_s": record.get("seconds"), "auto": auto})
    state["merges"] = state["merges"][-1000:]


def record_event(state: Dict[str, Any], kind: str, commit: str, now: Optional[float] = None) -> None:
    """A revert or an owner-override push: both restart the auto-merge count."""
    state.setdefault("events", []).append({"kind": kind, "commit": commit, "at": time.time() if now is None else now})


def stats(state: Dict[str, Any]) -> Dict[str, Any]:
    merges = state.get("merges", [])
    verdicts = list(state.get("verdicts", {}).values())
    checks = [v.get("seconds") for v in verdicts if isinstance(v.get("seconds"), (int, float))]
    to_main = [m["at"] - m["opened"] for m in merges if m.get("opened")]
    events = state.get("events", [])
    mean = lambda xs: round(sum(xs) / len(xs), 1) if xs else None
    return {"merges": len(merges), "auto_merges": sum(1 for m in merges if m.get("auto")),
            "reverts": sum(1 for e in events if e["kind"] == "revert"),
            "owner_overrides": sum(1 for e in events if e["kind"] == "owner-override"),
            "full_checks": len(verdicts), "full_checks_passed": sum(1 for v in verdicts if v.get("ok")),
            "mean_full_check_s": mean(checks), "mean_pr_to_main_s": mean(to_main)}


def streak(state: Dict[str, Any]) -> int:
    last = max([e["at"] for e in state.get("events", [])] or [0.0])
    return sum(1 for m in state.get("merges", []) if m["at"] > last)


def door_slips(comments: List[Dict[str, Any]], owner: str) -> List[str]:
    """One-way requests that were used without an earlier `kit door yes <id>` from the Owner."""
    slips = []
    for index, comment in enumerate(comments):
        match = doors.USED.search(comment["body"])
        if not match:
            continue
        rid = match.group("id")
        earlier = comments[:index]
        if not any(c["author"] == owner and any(m.group("what") == rid for m in doors.YES.finditer(c["body"])) for c in earlier):
            slips.append(rid)
    return slips


def todo_count(todo_text: Optional[str]) -> int:
    return sum(1 for row in parse_rows(todo_text or "", "kit-todo") if row.kind == "todo")


def auto_merge_status(settings: Settings, state: Dict[str, Any], audit: Optional[Dict[str, Any]], slips: List[str],
                      todos: int, now: Optional[float] = None) -> Dict[str, Any]:
    now = time.time() if now is None else now
    need = int(settings.option("auto-merge-min-prs", str(MIN_PRS)))
    audit_age = now - epoch((audit or {}).get("time")) if audit else None
    conditions = [
        ("protected main verified", bool(audit and audit.get("ok") and audit_age is not None and audit_age < AUDIT_MAX_AGE_S),
         "no permission audit yet" if not audit else ("latest audit is clean" if audit.get("ok") else "the latest audit flags extra writers")
         + ("" if audit_age is None or audit_age < AUDIT_MAX_AGE_S else "; and it is over two days old")),
        ("%d certified PRs, none reverted" % need, streak(state) >= need,
         "%d merged since the last revert or owner-override push" % streak(state)),
        ("nothing through a one-way door without a yes", not slips, "slipped: %s" % ", ".join(slips) if slips else "none"),
        ("compliant (to-do list empty)", todos == 0, "%d to-do items left" % todos),
    ]
    off = settings.option("auto-merge", "") == "off"
    return {"on": all(ok for _, ok, _ in conditions) and not off, "owner_off": off,
            "conditions": [{"name": n, "ok": ok, "detail": d} for n, ok, d in conditions]}


def render_auto_merge(status: Dict[str, Any]) -> List[str]:
    lines = ["Auto-merge: %s" % ("ON" if status["on"] else "off" + (" (the Owner turned it off)" if status.get("owner_off") else ""))]
    lines += ["- %s %s: %s" % ("ok  " if c["ok"] else "MISS", c["name"], c["detail"]) for c in status["conditions"]]
    return lines


def due(state: Dict[str, Any], name: str, every: str, now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    period = {"hourly": 3600, "daily": 86400, "nightly": 86400, "weekly": 7 * 86400}.get(every, 86400)
    last = state.get("bots", {}).get(name, 0.0)
    return now - last >= period - 600


def flaky_lines(report: List[Dict[str, Any]]) -> List[str]:
    flagged = [f for f in report if f.get("flagged")]
    if not flagged:
        return ["None flagged."]
    return ["- %s: retried in %d of %d runs" % (f["feature"], f.get("retried", 0), f.get("runs", 0)) for f in flagged]


def replace_section(text: str, heading: str, body_lines: List[str]) -> str:
    """Replace the body of one `## heading` section of a Markdown file (append the section if missing)."""
    lines = text.splitlines()
    head = "## " + heading
    if head not in lines:
        return text.rstrip("\n") + "\n\n%s\n\n%s\n" % (head, "\n".join(body_lines))
    start = lines.index(head) + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    new = lines[:start] + [""] + body_lines + ([""] if end < len(lines) else []) + lines[end:]
    return "\n".join(new) + "\n"
