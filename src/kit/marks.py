"""`kit marks`: every preflight mark the kit can prove from evidence. The agent writes only the judgment lines.

    Plan and design first     applied when the PR adds docs/plans/*.md; otherwise the agent's line
    Every correction          with a `fix-proof` row on main: applied when a changed test fails on main and passes on
                              the PR, else "not used"; without one, the agent's line
    Feature proof             applied when every feature proof passed on this commit and the evidence is on the PR;
                              otherwise the agent's line
    Peer review               from the fresh-session review that ran on this commit, using main's reviewer rows
    One-way doors             the Owner's yes ids for one-way door requests on this PR's commits, or "not used"
    No comments               the comment check's result (with `option no-comments on` on main); otherwise the agent's
    Property tests            applied when a property row ran on this commit, else "not used"
    Formal model              applied when a model row ran on this commit and its invariants held, else "not used"
    Reusable verify driver    applied when the feature rows ran on this commit, else "not used"
    Keep written rules thin   applied when the PR adds no prose rules to AGENTS.md, CLAUDE.md or PREFLIGHT.md;
                              otherwise the agent's line

`kit pr` runs it as a preview. The Runner runs it on the checked commit and writes those lines into the PR body, so the
agent cannot type over them. A "not used" the agent wrote on a judgment habit becomes "skipped", so it still reaches
the Owner's sign-off box. "pending:" marks are previews of what only the Runner can prove.

When the diff shows a habit's trigger and kit-settings has no row for it (new parse/serialize functions, a new state list,
a third feature row with no verify row), the "not used" reason and `kit marks` say "consider a ... row", so the author
can add the row and a reviewer can raise it. It is a hint, never a mark.
"""
import re
from typing import Any, Dict, List, Optional, Tuple

from kit import doors, errors, fixproof, generate, gitutil, nocomments, preflight, review, rules
from kit.settings import Settings, parse_rows

KIT = "kit: "
PENDING = preflight.PENDING_PREFIX
PROSE_FILES = ("AGENTS.md", "CLAUDE.md", "PREFLIGHT.md")
PLAN = preflight.norm("Plan and design first")
CORRECTION = preflight.norm("Every correction becomes a check")
PROOF = preflight.norm("Feature proof with evidence")
REVIEW = preflight.norm("Peer review (fresh session)")
DOORS = preflight.norm("One-way doors")
COMMENTS = preflight.norm("No comments")
CLEANUP = preflight.norm("Clean up old patterns")
PROPERTY = preflight.norm("Property tests where useful")
FORMAL = preflight.norm("Formal model for hard state machines")
VERIFY = preflight.norm("Reusable verify driver")
BAN = preflight.norm("Ban what is easy to misuse")
THIN = preflight.norm("Keep written rules thin")
Mark = Tuple[str, str]
PARSER = re.compile(r"\b(?:def|function|func|fn)\s+((?:parse|serialize|deserialize|encode|decode)(?:[_A-Z]\w*)?)\b")
STATE_MACHINE = re.compile(r"^\s*(?:(?:class|enum)\s+(\w*State)\b|(?:(?:const|let|var|static|final)\s+)*(\w*STATES)\s*[:=])")
VERIFY_AT = 3


class Evidence:
    """What the marks are computed from. None means "not known on this side yet" (a preview)."""

    def __init__(self) -> None:
        self.plans: List[str] = []
        self.prose_added: List[str] = []
        self.lines_removed = 0
        self.files_with_removals = 0
        self.rule_rows_added: List[str] = []
        self.comments_on = False
        self.comment_problems: List[str] = []
        self.feature_rows = 0
        self.property_rows = 0
        self.model_rows = 0
        self.proofs: Optional[List[Dict[str, Any]]] = None
        self.evidence_posted = False
        self.named: List[str] = []
        self.reviewer_rows = 0
        self.reviews: Optional[List[Dict[str, Any]]] = None
        self.review_skipped = ""
        self.review_round: Optional[int] = None
        self.one_way_rows = 0
        self.doors: Optional[List[Tuple[str, bool]]] = None
        self.fix_proof_row = False
        self.test_files: List[str] = []
        self.code_changed: List[str] = []
        self.fix_proof: Optional[Dict[str, Any]] = None
        self.parsers_added: List[str] = []
        self.state_machines_added: List[str] = []
        self.feature_rows_after = 0
        self.verify_rows_after = 0
        self.author_judged: Dict[str, Tuple[bool, str]] = {}


def from_git(root: str, base: str, head: str, main_settings: Settings) -> Evidence:
    """Everything git alone shows: plans, prose rules, removals, new rule rows, new comments; and main's rows."""
    evidence = Evidence()
    changed = gitutil.changed_paths(base, head, cwd=root)
    evidence.plans = sorted(p for p in changed if p.startswith("docs/plans/") and p.endswith(".md")
                            and gitutil.show(head, p, cwd=root) is not None)
    added = nocomments.added_lines(root, base, head)
    evidence.prose_added = prose_rules(root, head, added, changed)
    evidence.lines_removed, evidence.files_with_removals = removals(root, base, head)
    evidence.rule_rows_added = new_rule_rows(gitutil.show(base, "kit-settings", cwd=root), gitutil.show(head, "kit-settings", cwd=root))
    evidence.comments_on = nocomments.is_on(main_settings)
    if evidence.comments_on:
        evidence.comment_problems = nocomments.find(root, base, head)
    evidence.feature_rows = len(main_settings.of("feature"))
    evidence.property_rows = len(main_settings.of("property"))
    evidence.model_rows = len(main_settings.of("model"))
    evidence.reviewer_rows = len(main_settings.of("reviewer"))
    evidence.review_skipped = review.review_skip(main_settings, changed)
    evidence.one_way_rows = len([r for r in main_settings.of("door") if r.args[1:2] == ["one-way"]])
    row = fixproof.row_of(main_settings)
    if row is not None:
        evidence.fix_proof_row = True
        evidence.test_files = fixproof.test_files(row, changed, lambda path: gitutil.show(head, path, cwd=root) is not None)
        folders = tuple(fixproof.test_folders(row))
        evidence.code_changed = sorted(p for p in changed if nocomments.is_code(p) and not (folders and p.startswith(folders))
                                       and p not in evidence.test_files)
    evidence.parsers_added, evidence.state_machines_added = row_triggers(root, head, added)
    after = parse_rows(gitutil.show(head, "kit-settings", cwd=root) or "")
    evidence.feature_rows_after = len([r for r in after if r.kind == "feature"])
    evidence.verify_rows_after = len([r for r in after if r.kind == "verify"])
    return evidence


def is_test_path(path: str) -> bool:
    """Test files hold parser names as fixture text, so they never hint a row."""
    parts = path.split("/")
    name = parts[-1]
    return any(p in ("test", "tests", "__tests__", "spec") for p in parts[:-1]) or name.startswith("test_") or \
        bool(re.search(r"(_test|\.test|\.spec)\.[A-Za-z]+$", name))


def row_triggers(root: str, head: str, added: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """Names on added code lines that suggest a habit row: parse/serialize/encode/decode functions (a property row) and
    state lists or State classes (a formal model), outside test files. A hint for the author and the reviewer, never a mark."""
    parsers, machines = [], []
    for path in sorted(added):
        if path.endswith(".md") or path == "kit-settings" or path in generate.GENERATED_FILES or is_test_path(path):
            continue
        lines = (gitutil.show(head, path, cwd=root) or "").splitlines()
        for number in sorted(added[path]):
            line = lines[number - 1] if 0 < number <= len(lines) else ""
            found = PARSER.search(line)
            if found:
                parsers.append(found.group(1))
            found = STATE_MACHINE.search(line)
            if found:
                machines.append(found.group(1) or found.group(2))
    return parsers, machines


def row_hints(e: Evidence) -> Dict[str, str]:
    """{habit: hint} when the diff shows a habit's trigger and no row covers it yet."""
    found = {}
    if e.parsers_added and not e.property_rows:
        found[PROPERTY] = "consider a property row: this PR adds %s" % ", ".join(e.parsers_added)
    if e.state_machines_added:
        found[FORMAL] = "consider a model row: this PR adds %s" % ", ".join(e.state_machines_added)
    if e.feature_rows_after >= VERIFY_AT and not e.verify_rows_after:
        found[VERIFY] = "consider a verify row: kit-settings has %d feature rows and no verify driver" % e.feature_rows_after
    return found


HABIT_SOURCE = "src/kit/preflight.py"


def prose_rules(root: str, head: str, added: Dict[str, Any], changed: Optional[List[str]] = None) -> List[str]:
    """Lines this change adds to the written rules, outside kit-managed blocks. A PREFLIGHT.md that is exactly the
    kit's own text is kit-managed, not new prose, except in the change that also edits the habits' source: that is
    where the kit's own rules are written, so their new lines count."""
    found = []
    writes_habits = HABIT_SOURCE in (changed or [])
    for path in PROSE_FILES:
        if path not in added:
            continue
        text = gitutil.show(head, path, cwd=root) or ""
        if path == "PREFLIGHT.md" and text == preflight.preflight_md() and not writes_habits:
            continue
        managed = managed_lines(text)
        for number, line in enumerate(text.splitlines(), 1):
            if number in added[path] and number not in managed and line.strip():
                found.append("%s:%d" % (path, number))
    return found


def managed_lines(text: str) -> set:
    inside, numbers = False, set()
    for number, line in enumerate(text.splitlines(), 1):
        if line.strip().startswith("<!-- kit:"):
            inside = True
        if inside:
            numbers.add(number)
        if line.strip().startswith("<!-- /kit:"):
            inside = False
    return numbers


def removals(root: str, base: str, head: str) -> Tuple[int, int]:
    total, files = 0, 0
    for line in gitutil.out(["diff", "--numstat", "%s...%s" % (base, head)], cwd=root).splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[1].isdigit() and int(parts[1]) and parts[2] not in generate.GENERATED_FILES:
            total += int(parts[1])
            files += 1
    return total, files


def new_rule_rows(before: Optional[str], after: Optional[str]) -> List[str]:
    def rows(text: Optional[str]) -> List[str]:
        return ["%s %s" % (r.kind, " ".join(r.args + ["%s=%s" % kv for kv in sorted(r.opts.items())]))
                for r in parse_rows(text or "") if r.kind in rules.RULE_KINDS]
    old = set(rows(before))
    return [row for row in rows(after) if row not in old]


def door_requests(gh: Any, repo: str, main_settings: Settings, root: str, base: str, head: str) -> Optional[List[Tuple[str, bool]]]:
    """One-way door requests on this PR's commits, from the doors issue (None when it cannot be read)."""
    owner = main_settings.role_login("owner")
    authors = [a for a in (owner, main_settings.role_login("agent")) if a]
    try:
        issue = gh.find_issue(repo, doors.ISSUE_TITLE, authors)
        if not issue:
            return []
        comments = doors.mark_tampered(gh, repo, gh.list_comments(repo, issue))
    except (errors.KitError, OSError):
        return None
    commits = gitutil.out(["rev-list", "%s..%s" % (base, head)], cwd=root).split()
    return doors.one_way_requests(comments, owner, authors, commits)


def plan_mark(e: Evidence) -> Optional[Mark]:
    return ("applied", KIT + "plan " + ", ".join(e.plans)) if e.plans else None


def correction_mark(e: Evidence) -> Optional[Mark]:
    if not e.fix_proof_row:
        return None
    if e.fix_proof is None:
        if e.test_files:
            return "skipped", PENDING + "the Runner runs the changed tests on main: " + ", ".join(e.test_files)
        return untested(e)
    if e.fix_proof.get("error"):
        return "skipped", KIT + "the fix proof could not run: " + e.fix_proof["error"]
    proven = e.fix_proof.get("proven") or []
    if proven:
        return "applied", KIT + "%s fail%s (or cannot run) on main and pass%s on this PR" % (
            ", ".join(proven), "s" if len(proven) == 1 else "", "es" if len(proven) == 1 else "")
    if not e.fix_proof.get("files"):
        return untested(e)
    status = "skipped" if e.code_changed else preflight.NOT_USED
    return status, KIT + "no changed test fails on main (%d ran)" % len(e.fix_proof["files"])


def untested(e: Evidence) -> Mark:
    """No test file changed: "not used" when no code changed either, a skip for the Owner when code did."""
    if e.code_changed:
        return "skipped", KIT + "code changed (%s) but no test file changed" % ", ".join(e.code_changed[:3] + (["..."] if len(e.code_changed) > 3 else []))
    return preflight.NOT_USED, KIT + "no test file changed"


def proof_mark(e: Evidence) -> Optional[Mark]:
    """proof_line with the features the author named kept in every line the kit writes, so the Runner keeps running them."""
    mark = proof_line(e)
    if mark is None or mark[0] == "applied" or not e.named:
        return mark
    return mark[0], "%s (named: %s)" % (mark[1], preflight.feature_reason(e.named))


def proof_line(e: Evidence) -> Optional[Mark]:
    """Applied only on passing proofs with evidence. When main has feature rows the kit decides every case, so an
    agent cannot mark it applied over a failed or missing proof. Without feature rows it is the agent's line. A feature
    row new in the PR has no row on main for the Runner to run, so the author's posted proof of it counts once the
    Runner has checked it (author_judged)."""
    features = [p for p in e.proofs or [] if p.get("kind") == "feature"]
    ran = [str(p.get("feature")) for p in features]
    checked = sorted(n for n, (counts, _) in e.author_judged.items() if counts and n not in ran)
    refused = {n: why for n, (counts, why) in e.author_judged.items() if not counts and n not in ran}
    not_run = [n for n in e.named if n not in ran and n not in checked]
    runner_ok = bool(features) and all(p.get("ok") for p in features) and e.evidence_posted
    if (runner_ok or not features) and refused:
        return "skipped", KIT + "; ".join(new_row_reason(n, refused[n]) for n in sorted(refused))
    if runner_ok or (checked and not features and e.proofs is not None):
        if not_run:
            return "skipped", KIT + "%s did not run on this commit" % preflight.feature_reason(not_run)
        parts = ["%s passed on this commit; the evidence is on the PR" % preflight.feature_reason(ran)] if ran else []
        parts += ["%s: %s" % (preflight.feature_reason([n]), e.author_judged[n][1]) for n in checked]
        return "applied", KIT + "; ".join(parts)
    if not e.feature_rows:
        return None
    if e.proofs is None:
        return "skipped", PENDING + "the Runner's full check runs the feature proofs"
    failed = [p["feature"] for p in features if not p.get("ok")]
    if failed:
        return "skipped", KIT + "feature proof %s failed on this commit" % ", ".join(failed)
    if not features:
        return "skipped", KIT + "no feature proof ran on this commit"
    return "skipped", KIT + "the proofs passed but their evidence is not on the PR"


def new_row_reason(name: str, why: str) -> str:
    return ("%s is new in this PR, so main's kit-settings has no row for the Runner to run, and the author's proof "
            "does not count yet: %s" % (preflight.feature_reason([name]), why))


def review_mark(e: Evidence) -> Mark:
    state, reason = review_verdict(e)
    if e.review_round and state == "applied":
        return state, reason + "; " + preflight.rounds_text(e.review_round)
    return state, reason


def review_verdict(e: Evidence) -> Mark:
    if e.review_skipped:
        return preflight.NOT_USED, KIT + "every changed file is under skip-review %s on main, so no peer review runs" % e.review_skipped
    if not e.reviewer_rows:
        return "skipped", KIT + "main's kit-settings has no reviewer rows"
    if e.reviews is None:
        return "skipped", PENDING + "the Runner reviews this commit in a fresh session after its full check passes"
    given = [r for r in e.reviews if r.get("verdict") in ("approve", "changes")]
    if given:
        return "applied", KIT + "reviewed on this commit by " + ", ".join(
            "%s (%s, %s)" % (r.get("tool"), r.get("verdict"), "counts" if r.get("counts") else "advice only") for r in given)
    if any(r.get("verdict") == "rejected" for r in e.reviews):
        return "skipped", KIT + "the only review came from the author's own session"
    if e.reviews:
        return "skipped", KIT + "no reviewer gave a verdict on this commit (%s)" % "; ".join(
            "%s: %s" % (r.get("tool"), r.get("problem") or "no verdict") for r in e.reviews)
    return "skipped", PENDING + "no review of this commit yet; it runs after the full check passes"


def doors_mark(e: Evidence) -> Mark:
    if not e.one_way_rows:
        return preflight.NOT_USED, KIT + "main has no one-way door rows"
    if e.doors is None:
        return "skipped", KIT + "the door requests issue could not be read"
    if not e.doors:
        return preflight.NOT_USED, KIT + "no one-way door used"
    waiting = [rid for rid, yes in e.doors if not yes]
    if waiting:
        return "skipped", KIT + "no Owner yes yet for one-way door request %s" % ", ".join(waiting)
    return "applied", KIT + "the Owner's yes for one-way door request %s" % ", ".join(rid for rid, _ in e.doors)


def comments_mark(e: Evidence) -> Optional[Mark]:
    if not e.comments_on:
        return None
    if e.comment_problems:
        return "skipped", KIT + "the comment check found %d new comment%s (%s)" % (
            len(e.comment_problems), "" if len(e.comment_problems) == 1 else "s", e.comment_problems[0].split(": ", 1)[0])
    return "applied", KIT + "the comment check found no new comments"


def ran(e: Evidence, kind: str) -> List[Dict[str, Any]]:
    return [p for p in e.proofs or [] if p.get("kind") == kind and not p.get("skipped")]


def row_mark(e: Evidence, kind: str, main_rows: int, habit: str) -> Mark:
    """A habit served by `kind` rows: applied when they ran and passed on this commit, skipped when one failed or the
    full check has yet to run main's rows, otherwise not used (with a hint when the PR adds what the habit is for)."""
    done = ran(e, kind)
    if done:
        failed = [p["feature"] for p in done if not p.get("ok")]
        if failed:
            return "skipped", KIT + "%s row %s failed on this commit" % (kind, ", ".join(failed))
        return "applied", KIT + "%s row%s ran on this commit: %s" % (kind, "" if len(done) == 1 else "s", ", ".join(p["feature"] for p in done))
    if e.proofs is None and main_rows:
        return "skipped", PENDING + "the Runner's full check runs the %s rows" % kind
    return preflight.NOT_USED, with_hint(KIT + "no %s row ran" % kind, e, habit)


def property_mark(e: Evidence) -> Mark:
    return row_mark(e, "property", e.property_rows, PROPERTY)


def verify_mark(e: Evidence) -> Mark:
    done = ran(e, "feature")
    if done:
        failed = [p["feature"] for p in done if not p.get("ok")]
        if failed:
            return "skipped", KIT + "feature row%s %s failed on this commit" % ("" if len(failed) == 1 else "s", ", ".join(failed))
        if e.feature_rows_after >= VERIFY_AT and not e.verify_rows_after:
            return "skipped", KIT + "the feature rows ran on this commit (%d), but kit-settings has %d feature rows and no verify row" % (
                len(done), e.feature_rows_after)
        return "applied", KIT + "the feature rows ran on this commit (%d)" % len(done)
    if e.proofs is None and e.feature_rows:
        return "skipped", PENDING + "the Runner's full check runs the feature rows"
    return preflight.NOT_USED, with_hint(KIT + "no feature rows ran", e, VERIFY)


def formal_mark(e: Evidence) -> Mark:
    return row_mark(e, "model", e.model_rows, FORMAL)


def with_hint(reason: str, e: Evidence, habit: str) -> str:
    hint = row_hints(e).get(habit)
    return "%s; %s" % (reason, hint) if hint else reason


def thin_mark(e: Evidence) -> Optional[Mark]:
    if e.prose_added:
        return None
    return "applied", KIT + "no prose rules added to AGENTS.md, CLAUDE.md or PREFLIGHT.md"


def compute(e: Evidence) -> Dict[str, Mark]:
    """{normalised habit: (status, reason)} for every habit the kit can decide; the rest are the agent's."""
    found: Dict[str, Optional[Mark]] = {
        PLAN: plan_mark(e), CORRECTION: correction_mark(e), PROOF: proof_mark(e), REVIEW: review_mark(e), DOORS: doors_mark(e), COMMENTS: comments_mark(e),
        PROPERTY: property_mark(e), FORMAL: formal_mark(e),
        VERIFY: verify_mark(e), THIN: thin_mark(e)}
    return {habit: mark for habit, mark in found.items() if mark is not None}


def hints(e: Evidence) -> List[str]:
    """Facts and prompts that help with the judgment lines; the agent still writes those lines."""
    found = []
    if not e.plans:
        found.append("Plan and design first: this PR adds no plan in docs/plans/; write one line on the design and why no "
                     "plan was needed")
    if e.prose_added:
        found.append("Keep written rules thin: this PR adds or rewrites %d prose rule line%s; say why each one cannot be a check" % (
            len(e.prose_added), "" if len(e.prose_added) == 1 else "s"))
    if e.lines_removed:
        found.append("Clean up old patterns: this PR removes %d line%s in %d file%s" % (
            e.lines_removed, "" if e.lines_removed == 1 else "s", e.files_with_removals, "" if e.files_with_removals == 1 else "s"))
    else:
        found.append("Clean up old patterns: this PR removes no lines")
    if e.rule_rows_added:
        found.append("Ban what is easy to misuse: new rule rows in kit-settings: " + "; ".join(e.rule_rows_added))
    else:
        found.append("Ban what is easy to misuse: no new forbid, restrict, no-skip or also-update rows")
    names = {PROPERTY: "Property tests where useful", FORMAL: "Formal model for hard state machines", VERIFY: "Reusable verify driver"}
    for habit, hint in row_hints(e).items():
        found.append("%s: %s" % (names[habit], hint))
    return found


CONTESTED = (THIN,)
UNPROVEN = "the kit could not prove it on this commit"


def decide(previous: Dict[str, Mark], kit_marks: Dict[str, Mark]) -> Dict[str, Mark]:
    """The agent's marks with the kit's on top. A line in the body that says it is the kit's ("kit: " or "pending: ")
    but that the kit did not decide this time is stale or typed by the agent, so it is dropped. An agent's "not used"
    on a habit the kit did not decide is a skip, and so is an agent's "applied" on Keep written rules thin when the
    PR adds prose rules (the agent says why each one cannot be a check; the Owner decides)."""
    decided = {}
    for habit, (status, reason) in previous.items():
        if habit in kit_marks or reason.startswith((KIT, PENDING)):
            continue
        if status == preflight.NOT_USED:
            status = "skipped"
        elif status == "applied" and habit in CONTESTED:
            status, reason = "skipped", UNPROVEN + (": " + reason if reason else "")
        decided[habit] = (status, reason)
    decided.update(kit_marks)
    return decided


def section(habits: List[str], decided: Dict[str, Mark], hint_lines: List[str]) -> str:
    text = preflight.template(habits, decided)
    if hint_lines:
        text += "\n\n" + preflight.HINTS_INTRO + "\n" + "\n".join("- _%s_ \u2014 %s" % tuple(h.split(": ", 1)) for h in hint_lines)
    return text


def rewrite_body(body: str, habits: List[str], kit_marks: Dict[str, Mark], hint_lines: List[str]) -> str:
    """The PR body with the kit's marks written over the preflight section; the agent's judgment lines are kept."""
    decided = decide(preflight.parse_marks(body), kit_marks)
    return preflight.replace_section(body, section(habits, decided, hint_lines))


def render(habits: List[str], kit_marks: Dict[str, Mark], hint_lines: List[str]) -> str:
    lines = []
    for habit in preflight.unique_habits(habits):
        mark = kit_marks.get(preflight.norm(habit))
        lines.append("%-38s %s" % (habit, ("%s: %s" % mark) if mark else "(yours: judgment)"))
    return "\n".join(lines + [""] + ["hint: " + h for h in hint_lines])
