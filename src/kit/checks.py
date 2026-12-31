"""Check levels and the checks they run. A level is a row in kit-settings: a set of checks, a queue, and who may trigger it.

Built-in checks only read files and never run project code: settings, secrets, rules, comments, overview, docs,
commits, preflight. Project checks are `check` rows with `run=`; they run in the level's queue, as whatever user the caller
chooses (the runner user under the Gatekeeper's supervisor).
"""
import os
import re
import shlex
import tempfile
import time
from typing import Callable, Dict, List, Optional, Set

from kit import (checkcache, doors, errors, fixproof, generate, gitutil, lessons, nocomments, overview, picktests, preflight, proofs, queues,
                 review, rules, secretguard)
from kit.settings import Row, Settings, load_text, parse_rows

BUILTIN = ("settings", "secrets", "rules", "comments", "overview", "docs", "commits", "preflight", "proofs")
DEFAULT_LEVELS = [
    Row("level", ["instant"], {"checks": "settings,secrets,rules,comments", "queue": "express", "trigger": "any"}, 0, "default"),
    Row("level", ["quick-check"], {"checks": "instant,overview,docs,commits,preflight,@standard", "queue": "standard", "trigger": "any"}, 0, "default"),
    Row("level", ["full-check"], {"checks": "quick-check,@all,proofs", "queue": "heavy", "trigger": "runner"}, 0, "default"),
    Row("level", ["nightly"], {"checks": "full-check", "queue": "heavy", "trigger": "scheduler"}, 0, "default"),
    Row("level", ["release-run"], {"checks": "proofs", "queue": "heavy", "trigger": "scheduler"}, 0, "default"),
]
QUICK_CHECK_OPTION = "quick-check"
QUICK_CHECK_PLACES = ("github", "runner")
QUICK_CHECK_WORKFLOW = ".github/workflows/kit-quick-check.yml"
REQUIRED_DOCS = ["README.md", "AGENTS.md", "PREFLIGHT.md", "docs/STATUS.md", "docs/CHANGELOG.md", "docs/BACKLOG.md",
                 "docs/GLOSSARY.md", "docs/CODE_OVERVIEW.md"]
OWNER_ONLY = ["kit-settings", "kit-todo", "kit.lock", "PREFLIGHT.md", "AGENTS.md", ".kit/exceptions", ".github/workflows/"]
CO_AUTHOR = re.compile(r"^co-authored-by:", re.I | re.M)


class Context:
    """What a check run looks at."""

    def __init__(self, root: str, settings: Settings, base: Optional[str], head: str = "HEAD", pr_body: Optional[str] = None,
                 role: str = "agent", working: bool = True, all_files: bool = False, preflight_text: Optional[str] = None,
                 fingerprint_treeish: Optional[str] = None, edit_head: Optional[str] = None,
                 proof_runner: Optional[proofs.Runner] = None, evidence_root: Optional[str] = None,
                 history: Optional[List[Dict[str, object]]] = None, only: Optional[List[str]] = None,
                 seed: Optional[int] = None, touched: Optional[Dict[str, str]] = None):
        self.root = root
        self.settings = settings
        self.base = base
        self.head = head
        self.pr_body = pr_body
        self.role = role
        self.working = working
        self.all_files = all_files
        self.preflight_text = preflight_text
        self.fingerprint_treeish = fingerprint_treeish
        self.edit_head = edit_head or head
        self.proof_runner = proof_runner
        self.evidence_root = evidence_root or os.path.join(root, proofs.EVIDENCE_DIR)
        self.history = history or []
        self.only = only
        self.seed = seed
        self.touched = touched
        self.unknown_named: List[str] = []
        if touched is not None:
            named, self.unknown_named = proofs.named_in_pr(pr_body, [p.name for p in proofs.all_proofs(settings)] + list(touched))
            self.touched = dict(named, **touched)
            if only is None:
                self.only = sorted(self.touched)
        self._changed: Optional[Set[str]] = None

    def changed(self) -> Set[str]:
        if self._changed is None:
            paths: Set[str] = set()
            if self.base:
                paths.update(gitutil.changed_paths(self.base, self.head, cwd=self.root))
            if self.working:
                paths.update(gitutil.working_changes(cwd=self.root))
            self._changed = paths
        return self._changed

    def todo_rows(self) -> List[Row]:
        path = os.path.join(self.root, "kit-todo")
        if not os.path.isfile(path):
            return []
        with open(path, encoding="utf-8") as handle:
            return parse_rows(handle.read(), "kit-todo")


class Result:
    def __init__(self, name: str, ok: bool, lines: List[str], advisory: bool = False, seconds: float = 0.0, queue: str = "",
                 data: Optional[object] = None):
        self.data = data
        self.name = name
        self.ok = ok
        self.lines = lines
        self.advisory = advisory
        self.seconds = seconds
        self.queue = queue

    def to_dict(self) -> Dict[str, object]:
        return {"name": self.name, "ok": self.ok, "advisory": self.advisory, "seconds": round(self.seconds, 2),
                "queue": self.queue, "lines": secretguard.scrub_lines(self.lines)[:200], "data": self.data}


def levels(settings: Settings) -> Dict[str, Row]:
    rows = {row.name: row for row in DEFAULT_LEVELS}
    rows.update({row.name: row for row in settings.of("level")})
    return rows


def expand(level: str, settings: Settings, seen: Optional[Set[str]] = None) -> List[str]:
    """Check names a level runs, in order. `@standard` = project checks outside the heavy queue; `@all` = every project check."""
    table = levels(settings)
    if level not in table:
        raise errors.KitError("unknown check level `%s`; levels: %s" % (level, ", ".join(sorted(table))))
    seen = seen or set()
    if level in seen:
        raise errors.KitError("check level `%s` includes itself" % level)
    seen = seen | {level}
    project = settings.of("check")
    names: List[str] = []
    for item in table[level].list_opt("checks"):
        if item in table:
            parts = expand(item, settings, seen)
        elif item == "@standard":
            parts = [row.name for row in project if row.opts.get("queue", "standard") != "heavy"]
        elif item == "@all":
            parts = [row.name for row in project]
        elif item in BUILTIN or any(row.name == item for row in project):
            parts = [item]
        else:
            raise errors.KitError("check level `%s` names `%s`, which is not a check; add a `check %s run=...` row" % (level, item, item))
        names += [p for p in parts if p not in names]
    return names


def may_trigger(level_row: Row, role: str) -> bool:
    allowed = level_row.list_opt("trigger") or ["any"]
    return "any" in allowed or role in allowed


def quick_check_on_github(settings: Settings) -> bool:
    """False with `option quick-check runner`: no GitHub Actions job, the Runner's full check runs the quick check."""
    return settings.option(QUICK_CHECK_OPTION, QUICK_CHECK_PLACES[0]) != "runner"


def quick_check_problems(settings: Settings, root: str) -> List[str]:
    place = settings.option(QUICK_CHECK_OPTION, QUICK_CHECK_PLACES[0])
    if place not in QUICK_CHECK_PLACES:
        return ["option %s is %s; it takes %s" % (QUICK_CHECK_OPTION, place, " or ".join(QUICK_CHECK_PLACES))]
    if place == "runner" and os.path.exists(os.path.join(root, QUICK_CHECK_WORKFLOW)):
        return ["option %s runner says no GitHub job runs the quick check, but %s still does; delete that file" % (
            QUICK_CHECK_OPTION, QUICK_CHECK_WORKFLOW)]
    return []


def suite_folders(settings: Settings, suite: str) -> List[str]:
    row = settings.first("suite", suite)
    return row.list_opt("folders") if row else []


def run_builtin(name: str, ctx: Context) -> Result:
    started = time.time()
    lines: List[str] = []
    advisory = False
    if name == "settings":
        lines += ["warning: " + w for w in ctx.settings.warnings + doors.settings_notes(ctx.settings) + lessons.settings_notes(ctx.settings)]
        found = (proofs.problems(ctx.settings, ctx.root) + doors.settings_problems(ctx.settings) + review.settings_problems(ctx.settings)
                 + review.guide_problems(ctx.settings, ctx.root) + lessons.settings_problems(ctx.settings)
                 + fixproof.settings_problems(ctx.settings) + quick_check_problems(ctx.settings, ctx.root))
        lines += found
        ok = not found
    elif name == "proofs":
        runner = ctx.proof_runner or local_proof_runner(ctx.root)
        results = proofs.run_all(ctx.settings, runner, ctx.evidence_root, ctx.history, ctx.only, ctx.seed)
        if ctx.role == "agent":
            dirty = bool([p for p in gitutil.working_changes(ctx.root) if not p.startswith(".kit/")])
            with tempfile.TemporaryDirectory() as dest:
                files = proofs.collect(ctx.evidence_root, dest, [item["evidence_dir"] for item in results])
                proofs.record_journeys(results, files)
            proofs.save_summary(ctx.evidence_root, results, gitutil.rev("HEAD", cwd=ctx.root) or "", dirty)
        failed = proofs.failed_required(results, runner_side=ctx.role == "runner")
        lines = proofs.verdict_lines(results)
        every = proofs.all_proofs(ctx.settings)
        if ctx.unknown_named:
            lines += ['the PR names feature "%s" in its Feature proof mark, but kit-settings has no feature or property by that name. '
                      'Valid names: %s' % (n, ", ".join('"%s"' % p.name for p in every) or "none") for n in ctx.unknown_named]
        if ctx.touched is not None and every:
            lines += proofs.scope_lines(ctx.touched, [r["feature"] for r in results], {p.name: p.kind for p in every})
            if ctx.role == "agent":
                lines += ['%s "%s": its command names no file in the repo, so a PR runs it only when its row changes or the PR names it'
                          % (p.kind, p.name) for p in every if not proofs.proof_files(p.command) and p.name not in ctx.touched]
        return Result(name, not failed and not ctx.unknown_named, lines or ["no feature proofs yet (`feature` rows)"],
                      False, time.time() - started, "heavy", results)
    elif name == "secrets":
        values = secretguard.local_values(ctx.root) if ctx.role == "agent" else {}
        found = []
        if ctx.base:
            found += secretguard.scan_range(ctx.root, ctx.base, ctx.head, values)
        if ctx.working:
            found += secretguard.scan_working(ctx.root, values)
        if ctx.all_files:
            found += secretguard.tree_findings(ctx.root, values)
        found = sorted(set(found))
        ok = not found
        if found:
            lines += secretguard.report(found).splitlines()
    elif name == "rules":
        rule_rows = [r for r in ctx.settings.rows if r.kind in rules.RULE_KINDS]
        changed = None if ctx.all_files else ctx.changed()
        found = rules.check_rules(ctx.root, rule_rows, changed)
        if ctx.all_files and ctx.base:
            found += [v for v in rules.check_rules(ctx.root, [r for r in rule_rows if r.kind == "also-update"], ctx.changed())]
        new, tolerated = rules.split_by_todo(found, ctx.todo_rows())
        ok = not new
        lines += [v.text() for v in new]
        lines += ["to-do (listed in kit-todo, fix before the deadline): " + v.text() for v in tolerated]
    elif name == "comments":
        ok = True
        target = ctx.settings
        if ctx.working and ctx.base:
            target = load_text(gitutil.show(ctx.base, "kit-settings", cwd=ctx.root) or "")
        if not nocomments.is_on(target):
            lines.append("off: `option %s off` in kit-settings disables this check" % nocomments.OPTION)
        elif ctx.base:
            lines += nocomments.find(ctx.root, ctx.base, None if ctx.working else ctx.edit_head)
            ok = not lines
    elif name == "overview":
        problems = overview.stale_areas(ctx.root, ctx.changed(), ctx.fingerprint_treeish)
        if ctx.base:
            authored = set(gitutil.changed_paths(ctx.base, ctx.edit_head, cwd=ctx.root))
            authored.update(gitutil.working_changes(cwd=ctx.root) if ctx.working else [])
        else:
            authored = set(ctx.changed())
        for path in sorted(authored):
            full = os.path.join(ctx.root, path)
            if os.path.dirname(path) == generate.OVERVIEW_DIR and path.endswith(".md") and os.path.isfile(full):
                with open(full, encoding="utf-8") as handle:
                    problems += overview.layout_problems(path, handle.read())
        ok = not problems
        lines += problems
    elif name == "docs":
        ok = True
        for path in REQUIRED_DOCS:
            if not os.path.isfile(os.path.join(ctx.root, path)):
                ok = False
                lines.append("%s is missing; every project has it (`kit install` makes a starting copy)" % path)
        readme = os.path.join(ctx.root, "README.md")
        if os.path.isfile(readme) and "```mermaid" not in open(readme, encoding="utf-8").read():
            ok = False
            lines.append("README.md has no Mermaid diagram; add one big-picture ```mermaid block of how the code areas connect")
        for path in sorted(ctx.changed()):
            if (path in generate.GENERATED_FILES or path.startswith(generate.CHANGELOG_ARCHIVE + "/")) and ctx.base and _hand_edited(ctx, path):
                ok = False
                lines.append("%s is generated; do not edit it by hand (use `kit changelog add`, `kit backlog add`, docs/overview/)" % path)
        for path, block in generate.BLOCKS.items():
            if path in ctx.changed() and ctx.base and _block_edited(ctx, path, block):
                ok = False
                lines.append("%s: the <!-- kit:%s --> block is generated; do not edit it by hand" % (path, block))
        for path in sorted(ctx.changed()):
            if path.startswith(generate.CHANGELOG_DIR + "/") and os.path.exists(os.path.join(ctx.root, path)):
                entry = path.split("/", 1)[1]
                if entry != ".gitkeep" and not generate.ENTRY_NAME.match(entry):
                    ok = False
                    lines.append("%s: changelog entries are named YYYY-MM-DD-<slug>.md; make them with `kit changelog add`" % path)
    elif name == "commits":
        ok = True
        if ctx.base:
            log = gitutil.out(["log", "--format=%H%n%B%n--kit-end--", "%s..%s" % (ctx.base, ctx.head)], cwd=ctx.root)
            for chunk in log.split("--kit-end--"):
                chunk = chunk.strip()
                if chunk and CO_AUTHOR.search(chunk):
                    ok = False
                    lines.append("commit %s has a Co-authored-by trailer; this repo uses none (reword the commit)" % chunk[:10])
    elif name == "preflight":
        if ctx.pr_body is None:
            ok, advisory = True, True
            lines.append("no PR body yet; the preflight list is checked when `kit pr` opens the PR")
        else:
            problems = preflight.check_body(ctx.pr_body, preflight.habits_from(ctx.preflight_text),
                                            evidence_only_pr=preflight.evidence_only(ctx.preflight_text))
            if ctx.touched is not None:
                problems += preflight.unnamed_feature_proof(ctx.pr_body, {n: w for n, w in ctx.touched.items()
                                                                           if w != proofs.NAMED_WHY})
            ok = not problems
            lines += problems
    else:
        raise errors.KitError("unknown built-in check %s" % name)
    return Result(name, ok, lines, advisory, time.time() - started)


def _hand_edited(ctx: Context, path: str) -> bool:
    """A generated file changed by the author (edit_head is the PR head, so the runner's own generation never counts).
    The install PR (no kit.lock on the base yet) writes them first, so nothing counts there."""
    if gitutil.show(ctx.base, "kit.lock", cwd=ctx.root) is None:
        return False
    if path in set(gitutil.changed_paths(ctx.base, ctx.edit_head, cwd=ctx.root)):
        return True
    return ctx.working and path in gitutil.working_changes(ctx.root)


def _block_edited(ctx: Context, path: str, block: str) -> bool:
    merge_base = gitutil.out(["merge-base", ctx.base, ctx.edit_head], cwd=ctx.root)
    before = generate.get_block(gitutil.show(merge_base, path, cwd=ctx.root), block)
    if ctx.working:
        full = os.path.join(ctx.root, path)
        after = generate.get_block(open(full, encoding="utf-8").read() if os.path.isfile(full) else None, block)
    else:
        after = generate.get_block(gitutil.show(ctx.edit_head, path, cwd=ctx.root), block)
    return before is not None and after != before


ProjectRunner = Callable[[Row, str, Optional[float]], queues.RunResult]


def local_project_runner(root: str, extra_env: Optional[Dict[str, str]] = None) -> ProjectRunner:
    def run(row: Row, queue: str, _cap: Optional[float]) -> queues.RunResult:
        env = dict(os.environ, **extra_env) if extra_env else None
        return queues.run(queue, ["/bin/sh", "-c", row.opts["run"]], check=row.name,
                          rerun_safe=row.opts.get("rerun-safe") == "yes", cwd=root, env=env)
    return run


def local_proof_runner(root: str) -> proofs.Runner:
    def run(line: str, label: str):
        outcome = queues.run("heavy", ["/bin/sh", "-c", line], check=label, cwd=root)
        return outcome.code, outcome.output
    return run


def run_level(level: str, ctx: Context, project_runner: Optional[ProjectRunner] = None,
              builtin_runner: Optional[Callable[[str, Context], Result]] = None, use_cache: bool = False,
              pick: bool = False) -> List[Result]:
    table = levels(ctx.settings)
    names = expand(level, ctx.settings)
    project = {row.name: row for row in ctx.settings.of("check")}
    pick = pick and project_runner is None
    project_runner = project_runner or local_project_runner(ctx.root)
    builtin_runner = builtin_runner or run_builtin
    results = []
    quick = level not in ("full-check", "nightly") and "@all" not in table[level].list_opt("checks")
    tree: List[str] = []
    for name in names:
        if name in BUILTIN:
            results.append(builtin_runner(name, ctx))
            tree.clear()
            continue
        row = project[name]
        if "run" not in row.opts:
            results.append(Result(name, False, ["%s: `check %s` has no run=\"...\" command" % (row.where(), name)]))
            continue
        folders = suite_folders(ctx.settings, row.opts.get("suite", ""))
        if quick and folders and not any(rules.in_any(p, folders) for p in ctx.changed()):
            results.append(Result(name, True, ["skipped: no changes in suite %s (%s)" % (row.opts["suite"], ", ".join(folders))]))
            continue
        queue = row.opts.get("queue", "standard")
        entry = ""
        if use_cache and checkcache.cacheable(row):
            if not tree:
                tree.append(checkcache.tree_hash(ctx.root))
            entry = checkcache.key(tree[0], row)
            hit = checkcache.load(entry)
            if hit is not None:
                results.append(Result(name, True, ["cached: passed on this exact tree at %s in %ss; `kit check --no-cache` runs it fresh"
                                                   % (hit.get("saved"), hit.get("seconds"))] + list(hit.get("lines") or []),
                                      False, 0.0, "cache", {"cached": True}))
                continue
        picked = None
        pick_off = ""
        run_row = project_runner
        if pick and quick and picktests.pickable(row):
            if not tree:
                tree.append(checkcache.tree_hash(ctx.root))
            try:
                picked = picktests.prepare(ctx.root, row, ctx.settings, tree[0])
                run_row = local_project_runner(ctx.root, picked.env)
            except (errors.KitError, OSError) as problem:
                pick_off = "test picking off, every test runs: %s" % problem
        started = time.time()
        try:
            outcome = run_row(row, queue, None)
        except BaseException:
            if picked is not None:
                picktests.discard(picked)
            raise
        seconds = time.time() - started
        tail = [l for l in secretguard.scrub(outcome.output).splitlines() if l.strip()][-40:]
        lines = tail if outcome.code else tail[-3:]
        if pick_off:
            lines = [pick_off] + lines
        data = None
        a_picked_run = picked is not None and picked.ids is not None
        save_pass = bool(entry) and outcome.code == 0 and not a_picked_run
        after = checkcache.tree_hash(ctx.root) if picked is not None or save_pass else ""
        if picked is not None:
            lines = [picked.line()] + lines + picktests.finish(picked, outcome.code == 0, after)
            data = {"picked": None if picked.ids is None else len(picked.ids), "known": len(picked.known)}
        if save_pass:
            if after == tree[0]:
                checkcache.save(entry, name, lines, seconds)
            else:
                tree[0] = after
                lines = lines + ["not cached: the working tree changed while this check ran"]
        else:
            tree.clear()
        results.append(Result(name, outcome.code == 0, lines, False, seconds, outcome.queue, data))
    return results


def verdict(results: List[Result]) -> bool:
    return all(r.ok or r.advisory for r in results)


def render(level: str, results: List[Result]) -> str:
    ok = verdict(results)
    lines = []
    for result in results:
        mark = "ok  " if result.ok else ("note" if result.advisory else "FAIL")
        lines.append("%s %-12s %.1fs%s" % (mark, result.name, result.seconds, (" (%s queue)" % result.queue) if result.queue else ""))
        for line in secretguard.scrub_lines(result.lines) if result.lines else []:
            lines.append("       " + line)
    failed = [r.name for r in results if not r.ok and not r.advisory]
    lines.append("")
    lines.append(("PASS: %s, %d checks" % (level, len(results))) if ok else ("FAIL: %s: %s" % (level, ", ".join(failed))))
    return "\n".join(lines)


def owner_files_changed(changed: Set[str], owner_only: Optional[List[str]] = None) -> List[str]:
    """The changed files that need the Owner's yes: the kit's list, or owner_only when a project adds to it
    (review.always_reviewed adds the review guide)."""
    return sorted(p for p in changed if rules.in_any(p, OWNER_ONLY if owner_only is None else owner_only))


def shell_command(row: Row) -> List[str]:
    return ["/bin/sh", "-c", row.opts["run"]]


def quote(cmd: List[str]) -> str:
    return " ".join(shlex.quote(c) for c in cmd)
