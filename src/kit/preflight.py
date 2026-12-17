"""PREFLIGHT.md habits, the preflight list in each PR body, and the sign-off box.

Every PR marks each habit **applied**, **skipped** with a reason, or **waived** (the Owner approves). A skip needs the
Owner's tick, like a waiver; a trusted peer reviewer that agrees (`ACCEPT-SKIP:`) only adds a note beside the line.
The PR body's list shows ✅ (applied) and ⬜ (not applied) as plain marks, never checkboxes: only the Gatekeeper's
sign-off box comment has boxes, one per skipped and waived item and per to-do item a migration leaves, and a line
counts as ticked only if the last edit of that line is the Owner's own.
"""
import re
from typing import Dict, List, Optional, Tuple

HABITS = [
    ("Design first", "make the mistake impossible in code or structure first."),
    ("Every correction becomes a check", "a fix that could recur gets a test, lint or rule."),
    ("Feature proof with evidence", "\"done\" means shown working like a user would use it (screenshots, logs, video)."),
    ("Peer review (fresh session)", "a session that did not write the change reviews it."),
    ("Doors", "every item on the doors list needs the Owner's yes. Prefer archive to delete."),
    ("No comments", "clear code; the lint message carries the \"why\"."),
    ("Clean up old patterns", "agents copy what they see; delete dead code."),
    ("Property tests where useful", "generate inputs where examples miss cases."),
    ("Formal model for hard state machines", "model-check what tests cannot cover."),
    ("Reusable verify driver", "one script that drives the product like a user."),
    ("Ban what is easy to misuse", "a lint with a clear message beats advice."),
    ("Keep written rules thin", "if a rule can be a check, make it one."),
    ("Plan first", "a new feature, data or API change, anything on the doors list, or anything the Owner asks to plan starts "
                   "with a short plan in `docs/plans/<name>.md`; the PR links it. Smaller work may mark it skipped with a reason."),
    ("Script the chore", "if a step is too tedious for a human to do by hand every time, it is too tedious for an agent too: "
                         "make it a command, a generated file or a check."),
]
STATUSES = ("applied", "skipped", "waived")
SIGN_OFF_MARKER = "<!-- kit:sign-off -->"
APPLIED_MARK, OPEN_MARK = "\u2705", "\u2b1c"
NOTE_SEP = " \u2014 "
NOTE = re.compile(re.escape(NOTE_SEP) + r"_reviewer agrees \([^)]*\)_$")
LINE = re.compile(r"^\s*[-*]\s*(?:\[[ xX]\]\s*|[\u2705\u2b1c]\ufe0f?\s*)?(?P<name>[^:\n]+?)\s*:\s*(?P<status>applied|skipped|waived)\b\s*[:\-\u2014]*\s*(?P<reason>.*)$", re.I)
CHECKBOX = re.compile(r"^\s*[-*]\s*\[(?P<mark>[ xX])\]\s*(?P<text>.+?)\s*$")


def preflight_md() -> str:
    lines = ["# Preflight: good habits", "",
             "Kit-managed and owner-only. Every plan and PR marks each habit **applied**, **skipped** with a reason, or "
             "**waived** (the Owner approves). `kit pr` writes the list; the preflight check fails if one is missing.", ""]
    for number, (name, text) in enumerate(HABITS, 1):
        lines.append("%d. **%s:** %s" % (number, name, text))
    return "\n".join(lines) + "\n"


def habits_from(preflight_text: Optional[str]) -> List[str]:
    if not preflight_text:
        return [name for name, _ in HABITS]
    names = re.findall(r"^\d+\.\s+\*\*(.+?):\*\*", preflight_text, re.M)
    return names or [name for name, _ in HABITS]


def norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def parse_marks(body: str) -> Dict[str, Tuple[str, str]]:
    marks = {}
    for line in (body or "").splitlines():
        match = LINE.match(line)
        if match:
            marks[norm(match.group("name"))] = (match.group("status").lower(), match.group("reason").strip())
    return marks


FEATURE_PROOF = "Feature proof with evidence"
NAMED_FEATURE = re.compile(r'feature "([^"]+)"')


def named_features(body: str) -> List[str]:
    """The features an applied Feature proof mark names as fixed or added: `applied: feature "sign in", feature "x"`."""
    mark = parse_marks(body).get(norm(FEATURE_PROOF))
    if not mark or mark[0] != "applied":
        return []
    return list(dict.fromkeys(NAMED_FEATURE.findall(mark[1])))


def feature_reason(names: List[str]) -> str:
    return ", ".join('feature "%s"' % n for n in names)


def feature_mark(names: List[str]) -> str:
    return "%s: applied: %s" % (FEATURE_PROOF, feature_reason(names))


def unnamed_feature_proof(body: str, touched: Dict[str, str]) -> List[str]:
    """An applied Feature proof mark must say which feature it proves, unless the PR adds or changes a feature row or proof."""
    mark = parse_marks(body).get(norm(FEATURE_PROOF))
    if mark and mark[0] == "applied" and not named_features(body) and not touched:
        return ['preflight: `%s` is applied but names no feature, and this PR adds or changes no feature row or proof. '
                'Name the feature it fixes or adds with `kit pr --feature "name"` (it becomes `applied: feature "name"`), '
                'or mark it skipped with a reason' % FEATURE_PROOF]
    return []


def check_body(body: str, habits: List[str]) -> List[str]:
    """Problems with the preflight list: missing habits, and skips or waivers without a reason."""
    marks = parse_marks(body)
    problems = []
    for habit in habits:
        mark = marks.get(norm(habit))
        if mark is None:
            problems.append("preflight: `%s` is not marked; add `- %s: applied` (or skipped/waived with a reason)" % (habit, habit))
        elif mark[0] != "applied" and not mark[1]:
            problems.append("preflight: `%s` is %s without a reason; add one after the colon" % (habit, mark[0]))
    return problems


def template(habits: List[str], decided: Dict[str, Tuple[str, str]]) -> str:
    lines = ["## Preflight", ""]
    for habit in habits:
        status, reason = decided.get(norm(habit), ("", ""))
        reason = " ".join(reason.split())
        if status:
            mark = APPLIED_MARK if status == "applied" else OPEN_MARK
            lines.append("- %s %s: %s%s" % (mark, habit, status, (": " + reason) if reason else ""))
        else:
            lines.append("- %s %s: (applied / skipped: reason / waived: reason)" % (OPEN_MARK, habit))
    return "\n".join(lines)


def sign_off_items(body: str, habits: List[str], owner_files: List[str], todo_items: List[str]) -> List[Tuple[str, str]]:
    """(kind, text) for every line the Owner must clear: skipped (`skip`) and waived (`waiver`) habits, owner-only files,
    new to-do items. All of them stay with the Owner; a reviewer's agreement is only a note (runner.sign_off_items)."""
    marks = parse_marks(body)
    items = []
    for habit in habits:
        mark = marks.get(norm(habit))
        if mark and mark[0] in ("skipped", "waived"):
            items.append(("skip" if mark[0] == "skipped" else "waiver", "%s: %s: %s" % (habit, mark[0], " ".join(mark[1].split()))))
    items += [("owner-file", "owner-only file changed: %s" % path) for path in owner_files]
    items += [("todo", "to-do item: %s" % text) for text in todo_items]
    return items


def render_sign_off(items: List[Tuple[str, ...]], ticked: Optional[Dict[str, bool]] = None) -> str:
    """items are (kind, text) or (kind, text, note); a note shows after the line and is not part of what is ticked."""
    ticked = ticked or {}
    lines = [SIGN_OFF_MARKER, "### Sign-off box", "",
             "Owner: tick each line, or approve the PR. To-do items need a tick each. Only the Owner's own edits count."
             if items else "Nothing to sign off: no skipped or waived habits, no owner-only files, no to-do items.", ""]
    for item in items:
        text, note = item[1], (item[2] if len(item) > 2 else "")
        lines.append("- [%s] %s%s" % ("x" if ticked.get(text) else " ", text, (NOTE_SEP + "_" + note + "_") if note else ""))
    return "\n".join(lines) + "\n"


def checkbox_lines(body: str) -> Dict[str, bool]:
    lines = {}
    for line in (body or "").splitlines():
        match = CHECKBOX.match(line)
        if match:
            text = NOTE.sub("", match.group("text"))
            lines[text] = match.group("mark") in "xX"
    return lines


def owner_ticks(revisions: List[Dict[str, str]], owner: str) -> Dict[str, bool]:
    """Which lines count as ticked: ticked now, and the last revision that changed the line was made by the Owner.

    revisions are oldest first, each {"editor": login, "body": text} (GitHub's comment edit history).
    """
    last_editor: Dict[str, str] = {}
    state: Dict[str, bool] = {}
    for revision in revisions:
        lines = checkbox_lines(revision["body"])
        for text, mark in lines.items():
            if text not in state or state[text] != mark:
                last_editor[text] = revision["editor"]
            state[text] = mark
        for text in list(state):
            if text not in lines:
                del state[text]
                last_editor.pop(text, None)
    return {text: mark and bool(owner) and last_editor.get(text) == owner for text, mark in state.items()}


def cleared(items: List[Tuple[str, ...]], ticks: Dict[str, bool], owner_approved: bool) -> List[str]:
    """Lines still waiting on the Owner. An approval clears habit and owner-file lines; to-do items need their own tick."""
    waiting = []
    for item in items:
        kind, text = item[0], item[1]
        if ticks.get(text):
            continue
        if owner_approved and kind != "todo":
            continue
        waiting.append(text)
    return waiting
