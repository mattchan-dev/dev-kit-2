"""PREFLIGHT.md habits, the preflight list in each PR body, and the sign-off box.

PRs report evidence and exceptions. Marks are **applied**, **not used** (a fact the kit states, see kit.marks), **skipped** with a reason,
or **waived** (the Owner approves). A skip needs the Owner's tick, like a waiver; "not used" never reaches the Owner; a
trusted peer reviewer that agrees (`ACCEPT-SKIP:`) only adds a note beside the line. Old lists (14 habits, with
"Design first", "Plan first" and "Doors") still parse: those names map onto the merged and renamed habits.
The PR body's list shows ✅ (applied), ➖ (not used) and ⬜ (open) as plain marks, never checkboxes: only the Gatekeeper's
sign-off box comment has boxes, one per skipped and waived item and per to-do item a migration leaves, and a line
counts as ticked only if the last edit of that line is the Owner's own.
"""
import re
from typing import Callable, Dict, List, Optional, Tuple

HABITS = [
    ("Plan and design first", "make the mistake impossible in code or structure; a new feature, data or API change, "
                              "one-way door or anything the Owner asks to plan starts with a plan in `docs/plans/`."),
    ("Every correction becomes a check", "a fix that could recur is covered by a test, lint or rule; a small change to an existing test "
                                         "counts the same as a new one."),
    ("Feature proof with evidence", "\"done\" means shown working like a user would use it (screenshots, logs, video)."),
    ("Peer review (fresh session)", "a session that did not write the change reviews it."),
    ("One-way doors", "an irreversible decision needs the Owner's yes; prefer archive to delete."),
    ("No comments", "clear code; the lint message carries the \"why\"."),
    ("Clean up old patterns", "agents copy what they see; delete dead code."),
    ("Property tests where useful", "generate inputs where examples miss cases."),
    ("Formal model for hard state machines", "model-check what tests cannot cover; propose one when a change adds a state "
                                             "machine with more than a few states."),
    ("Reusable verify driver", "one script that drives the product like a user."),
    ("Ban what is easy to misuse", "a lint with a clear message beats advice."),
    ("Keep written rules thin", "if a rule can be a check, make it one."),
    ("Script the chore", "if a step is too tedious for a human to do by hand every time, it is too tedious for an agent too: "
                         "make it a command, a generated file or a check."),
]
ALIASES = {"design first": "plan and design first", "plan first": "plan and design first", "doors": "one way doors"}
STATUSES = ("applied", "not used", "skipped", "waived")
NOT_USED = "not used"
SECTION = "## Preflight"
PENDING_PREFIX = "pending: "
HINTS_INTRO = "Kit hints for the judgment lines:"
SIGN_OFF_MARKER = "<!-- kit:sign-off -->"
SIGN_OFF_LINK_MARKER = "<!-- kit:sign-off-link -->"
APPLIED_MARK, OPEN_MARK, NOT_USED_MARK = "\u2705", "\u2b1c", "\u2796"
NOTE_SEP = " \u2014 "
NOTE = re.compile(re.escape(NOTE_SEP) + r"_(?:reviewer agrees \([^)]*\)|peer review blocks: [^\n]*)_$")
LINE = re.compile(r"^\s*[-*]\s*(?:\[[ xX]\]\s*|[\u2705\u2b1c\u2796]\ufe0f?\s*)?(?P<name>[^:\n]+?)\s*:\s*(?P<status>applied|not used|skipped|waived)\b\s*[:\-\u2014]*\s*(?P<reason>.*)$", re.I)
CHECKBOX = re.compile(r"^\s*[-*]\s*\[(?P<mark>[ xX])\]\s*(?P<text>.+?)\s*$")


def comment_url(repo: str, number: int, comment_id: int) -> str:
    return "https://github.com/%s/pull/%d#issuecomment-%d" % (repo, number, comment_id)


sign_off_url = comment_url


def split_sign_off_link(body: str) -> Tuple[str, str]:
    """(the PR body's sign-off link line or "", the body without any link line), wherever the line is."""
    lines = (body or "").split("\n")
    links = [i for i, line in enumerate(lines) if line.startswith(SIGN_OFF_LINK_MARKER)]
    if not links:
        return "", body or ""
    rest = [line for i, line in enumerate(lines) if i not in links]
    start = links[0]
    if start < len(rest) and not rest[start].strip():
        del rest[start]
    return lines[links[0]], "\n".join(rest).lstrip("\n")


def with_sign_off_link(body: str, url: str) -> str:
    """The PR body starting with one line that links the Owner to the sign-off box."""
    return "%s**Owner:** [sign-off box](%s)\n\n%s" % (SIGN_OFF_LINK_MARKER, url, split_sign_off_link(body)[1])


EVIDENCE_HEADING = "# Preflight: evidence and exceptions"


def preflight_md() -> str:
    lines = [EVIDENCE_HEADING, "",
             "Kit-managed and owner-only. On ordinary PRs, show what changed and the evidence. Kit reports what it can check, "
             "including **not used**. Mark exceptions **skipped** or **waived** with a reason. One-way requests still mark every habit.", ""]
    for number, (name, text) in enumerate(HABITS, 1):
        lines.append("%d. **%s:** %s" % (number, name, text))
    return "\n".join(lines) + "\n"


def habits_from(preflight_text: Optional[str]) -> List[str]:
    if not preflight_text:
        return [name for name, _ in HABITS]
    names = re.findall(r"^\d+\.\s+\*\*(.+?):\*\*", preflight_text, re.M)
    return names or [name for name, _ in HABITS]


def norm(name: str) -> str:
    key = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
    return ALIASES.get(key, key)


RUNNER_CHECKS = {norm(name) for name in ("Peer review (fresh session)", "One-way doors", "No comments",
                                         "Property tests where useful", "Formal model for hard state machines",
                                         "Reusable verify driver")}
PENDING_CHECKS = RUNNER_CHECKS | {norm("Feature proof with evidence"), norm("Every correction becomes a check")}


def is_open(status: str) -> bool:
    return status in ("skipped", "waived")


def section_span(lines: List[str]) -> Optional[Tuple[int, int]]:
    """(heading index, end of its list) of the first `## Preflight` heading outside a code fence (``` or ~~~), or None. The list is
    the bullet lines after the heading, past any blank lines; the kit's hint lines that follow it belong to it too."""
    fence, start = "", None
    for index, line in enumerate(lines):
        marker = line.lstrip()[:3]
        if marker in ("```", "~~~") and fence in ("", marker):
            fence = "" if fence else marker
        elif not fence and line.strip() == SECTION:
            start = index
            break
    if start is None:
        return None

    def skip(i: int, keep: Callable[[str], bool]) -> int:
        while i < len(lines) and keep(lines[i]):
            i += 1
        return i

    end = skip(skip(start + 1, lambda l: not l.strip()), lambda l: l.startswith(("- ", "* ")))
    after = skip(end, lambda l: not l.strip())
    if after < len(lines) and lines[after] == HINTS_INTRO:
        end = skip(after + 1, lambda l: l.startswith("- _"))
    return start, end


def mark_lines(body: str) -> List[str]:
    """The lines that may hold marks: the preflight section's list when the body has one, so a mark pasted or quoted
    anywhere else in the body never counts; the whole text when it has none (marks given one per line)."""
    lines = (body or "").splitlines()
    span = section_span(lines)
    return lines[span[0] + 1:span[1]] if span else lines


def parse_marks(body: str) -> Dict[str, Tuple[str, str]]:
    marks = {}
    prefix = "- " + OPEN_MARK + " "
    for line in mark_lines(body):
        if line.startswith(prefix):
            name, _, reason = line[len(prefix):].partition(": ")
            if reason.startswith(PENDING_PREFIX) and norm(name) in PENDING_CHECKS:
                line = "- %s: skipped: %s" % (name, reason)
        match = LINE.match(line)
        if match:
            key = norm(match.group("name"))
            mark = (" ".join(match.group("status").lower().split()), match.group("reason").strip())
            if key not in marks or (marks[key][0] == "applied" and mark[0] != "applied"):
                marks[key] = mark
    return marks


FEATURE_PROOF = "Feature proof with evidence"
NAMED_FEATURE = re.compile(r'(?:feature|property|model) "([^"]+)"')


def named_features(body: str) -> List[str]:
    """The features an applied Feature proof mark names as fixed or added: `applied: feature "sign in", feature "x"`. The
    kit's own line ("kit: " or "pending: ") keeps the names in any status, so a skip the kit wrote still names them."""
    mark = parse_marks(body).get(norm(FEATURE_PROOF))
    if not mark or not (mark[0] == "applied" or mark[1].startswith(("kit: ", PENDING_PREFIX))):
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


GUIDANCE = {norm(name) for name in ("Plan and design first", "Every correction becomes a check", "Clean up old patterns",
                                     "Ban what is easy to misuse", "Script the chore")}


def evidence_only(text: Optional[str]) -> bool:
    return (text or "").startswith(EVIDENCE_HEADING + "\n")


def pr_habits(habits: List[str], marks: Dict[str, Tuple[str, str]]) -> List[str]:
    """Keep reported facts and exceptions, custom requirements and the old split Plan/Design checklist."""
    if len(unique_habits(habits)) != len(habits):
        return habits
    return [name for name in habits if norm(name) not in GUIDANCE or norm(name) in marks]


def check_body(body: str, habits: List[str], evidence_only_pr: bool = False) -> List[str]:
    """Problems with the preflight list: missing habits, and skips or waivers without a reason."""
    marks = parse_marks(body)
    if evidence_only_pr:
        habits = pr_habits(habits, marks)
    problems = []
    for habit in unique_habits(habits):
        mark = marks.get(norm(habit))
        if mark is None:
            problems.append("preflight: `%s` is not marked; add `- %s: applied` (or skipped/waived with a reason)" % (habit, habit))
        elif mark[0] != "applied" and not mark[1]:
            problems.append("preflight: `%s` is %s without a reason; add one after the colon" % (habit, mark[0]))
    return problems


def unique_habits(habits: List[str]) -> List[str]:
    seen, kept = set(), []
    for habit in habits:
        if norm(habit) not in seen:
            seen.add(norm(habit))
            kept.append(habit)
    return kept


def mark_text(habit: str, status: str, reason: str, legacy: bool = False) -> str:
    if not legacy and status == "skipped" and reason.startswith(PENDING_PREFIX) and norm(habit) in PENDING_CHECKS:
        return reason
    return status + (": " + reason if reason else "")


def template(habits: List[str], decided: Dict[str, Tuple[str, str]]) -> str:
    """The preflight list for habits as the target's PREFLIGHT.md names them. A target still on the old list (Plan first
    and Design first apart) is judged by a kit that knows neither merged names nor "not used", so every old name gets its
    line and a "not used" fact is written as a skip that says so."""
    lines = [SECTION, ""]
    legacy = len(unique_habits(habits)) != len(habits)
    for habit in habits if legacy else unique_habits(habits):
        status, reason = decided.get(norm(habit), ("", ""))
        reason = " ".join(reason.split())
        if legacy and status == NOT_USED:
            status, reason = "skipped", (reason + " (not used)").strip()
        if status:
            mark = {"applied": APPLIED_MARK, NOT_USED: NOT_USED_MARK}.get(status, OPEN_MARK)
            lines.append("- %s %s: %s" % (mark, habit, mark_text(habit, status, reason, legacy)))
        else:
            lines.append("- %s %s: (applied / skipped: reason / waived: reason)" % (OPEN_MARK, habit))
    return "\n".join(lines)


def replace_section(body: str, section: str) -> str:
    """The body with its preflight section swapped for section: the `## Preflight` heading, its list and the kit's hint
    lines. Text after the list (another heading, a paragraph or bullets the agent wrote) is kept."""
    lines = (body or "").splitlines()
    span = section_span(lines)
    if span is None:
        return (body or "").rstrip("\n") + "\n\n" + section.rstrip("\n") + "\n"
    start, end = span
    rest = lines[end:]
    while rest and not rest[0].strip():
        rest.pop(0)
    return "\n".join(lines[:start] + section.rstrip("\n").splitlines() + ([""] + rest if rest else [])) + "\n"


def kit_made(habits: List[str], reason: str) -> Dict[str, Tuple[str, str]]:
    """The Runner supplies check results after the PR opens."""
    decided = {key: ("skipped", PENDING_PREFIX + "awaiting the Runner" if key in RUNNER_CHECKS else reason)
               for key in map(norm, habits)}
    decided[norm("Script the chore")] = ("applied", "the kit opened this PR")
    return decided


def sign_off_items(body: str, habits: List[str], owner_files: List[str], todo_items: List[str]) -> List[Tuple[str, str]]:
    """(kind, text) for every line the Owner must clear: skipped (`skip`) and waived (`waiver`) habits, owner-only files,
    new to-do items. All of them stay with the Owner; a reviewer's agreement is only a note (runner.sign_off_items)."""
    marks = parse_marks(body)
    items = []
    for habit in unique_habits(habits):
        mark = marks.get(norm(habit))
        if mark and mark[0] in ("skipped", "waived") and not mark[1].startswith(PENDING_PREFIX):
            items.append(("skip" if mark[0] == "skipped" else "waiver", "%s: %s: %s" % (habit, mark[0], " ".join(mark[1].split()))))
    items += [("owner-file", "owner-only file changed: %s" % path) for path in owner_files]
    items += [("todo", "to-do item: %s" % text) for text in todo_items]
    return items


def rounds_text(count: int) -> str:
    return "%d round%s" % (count, "" if count == 1 else "s")


def render_sign_off(items: List[Tuple[str, ...]], ticked: Optional[Dict[str, bool]] = None, not_ready: str = "",
                    review_round: Optional[int] = None, concerns: str = "") -> str:
    """items are (kind, text) or (kind, text, note); a note shows after the line and is not part of what is ticked.
    not_ready says why the box is not complete (the full check stopped before it listed owner-only files and to-do
    items), so an empty box never reads as "nothing to sign off" when nothing was checked. review_round shows as a plain
    line, never a tick box, so a new round never resets the Owner's ticks."""
    ticked = ticked or {}
    if not_ready:
        intro = ("Sign-off box not ready: %s. Owner-only files and to-do items are listed once the full check runs."
                 % not_ready.rstrip("."))
    elif [i for i in items if i[0] not in OPTIONAL_KINDS]:
        intro = "Owner: tick each line, or approve the PR. To-do items need a tick each. Only the Owner's own edits count."
    elif concerns:
        intro = "Review the findings before approving."
    elif items:
        intro = "Nothing required: no skipped or waived habits, no owner-only files, no to-do items. The lines below are optional."
    else:
        intro = "Nothing to sign off: no skipped or waived habits, no owner-only files, no to-do items."
    lines = [SIGN_OFF_MARKER, "### Sign-off box", ""]
    if concerns:
        lines += [concerns, ""]
    lines += [intro, ""]
    if review_round:
        lines += ["Peer review: %s" % rounds_text(review_round), ""]
    for item in items:
        text, note = item[1], (item[2] if len(item) > 2 else "")
        if item[0] == "info":
            lines.append("- %s%s" % (text, (NOTE_SEP + "_" + note + "_") if note else ""))
            continue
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


OPTIONAL_KINDS = ("override", "info")


def cleared(items: List[Tuple[str, ...]], ticks: Dict[str, bool], owner_approved: bool) -> List[str]:
    """Lines still waiting on the Owner. An approval clears habit and owner-file lines; to-do items need their own tick."""
    waiting = []
    for item in items:
        kind, text = item[0], item[1]
        if ticks.get(text) or kind in OPTIONAL_KINDS:
            continue
        if owner_approved and kind != "todo":
            continue
        waiting.append(text)
    return waiting
