"""`kit install`: put the kit in a new or existing repo, in one branch and one commit (then `kit pr` opens the PR).

Removes the old dev-kit (`kit/` folder, `kit.env`), adds kit.pyz, kit.lock and kit-settings, writes the docs every
project gets when missing, adds the quick check workflow, lists every existing rule violation in the migration to-do
list (`kit-todo`, with a deadline), and runs the one-time hot-file scan. `--dry-run` only prints the plan.
"""
import collections
import datetime
import json
import os
import shutil
import stat
from typing import Dict, List, Optional, Tuple

from kit import VERSION, generate, gitutil, lockfile, preflight, proofs, rules, templates
from kit.settings import load_text

HOT_FILE_SHARE = 0.3
HOT_FILE_COMMITS = 300
CODE_DIR_SKIP = {"docs", ".github", "changelog.d", "kit", ".kit", "node_modules", "build", "dist", ".git"}


class Plan:
    def __init__(self) -> None:
        self.actions: List[Tuple[str, str]] = []
        self.writes: Dict[str, str] = {}
        self.removals: List[str] = []
        self.notes: List[str] = []

    def write(self, path: str, text: str, why: str) -> None:
        self.writes[path] = text
        self.actions.append(("write", "%s (%s)" % (path, why)))

    def remove(self, path: str, why: str) -> None:
        self.removals.append(path)
        self.actions.append(("remove", "%s (%s)" % (path, why)))


def code_dirs(root: str) -> List[str]:
    tracked = gitutil.tracked_files(root) if gitutil.rev("HEAD", cwd=root) else []
    tops = sorted({p.split("/", 1)[0] for p in tracked if "/" in p})
    return [t + "/" for t in tops if t not in CODE_DIR_SKIP and not t.startswith(".")]


def hot_files(root: str) -> List[Tuple[str, int, int]]:
    """Files touched by a large share of recent commits: candidates for one-file-per-PR treatment."""
    if not gitutil.rev("HEAD", cwd=root):
        return []
    log = gitutil.out(["log", "-n", str(HOT_FILE_COMMITS), "--no-merges", "--format=format:--commit--", "--name-only"], cwd=root)
    commits = [c for c in log.split("--commit--") if c.strip()]
    counts = collections.Counter(p for c in commits for p in set(c.split()) if p)
    handled = {generate.CHANGELOG, generate.BACKLOG, generate.OVERVIEW, "CHANGELOG.md", "BACKLOG.md"}
    if len(commits) < 10:
        return []
    return [(path, n, len(commits)) for path, n in counts.most_common(20)
            if n / len(commits) >= HOT_FILE_SHARE and path not in handled]


def is_old_kit(root: str) -> bool:
    folder = os.path.join(root, "kit")
    return os.path.isdir(folder) and (os.path.exists(os.path.join(folder, "VERSION")) or os.path.isdir(os.path.join(folder, "tools")))


def is_ios(root: str) -> bool:
    for top, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in CODE_DIR_SKIP and not d.startswith(".")]
        if any(d.endswith((".xcodeproj", ".xcworkspace")) for d in dirs):
            return True
        if top.count(os.sep) - root.count(os.sep) > 3:
            dirs[:] = []
    return False


def mermaid_nodes(dirs: List[str]) -> str:
    if not dirs:
        return "    app[app]"
    names = [d.rstrip("/") for d in dirs]
    lines = ["    %s[%s]" % (generate.slug(n).replace("-", "_") or "area", n) for n in names]
    return "\n".join(lines)


def make_plan(root: str, pyz: bytes, owner: str = "<owner>", agent: str = "<agent>", public_key: str = "",
              deadline: Optional[str] = None) -> Plan:
    plan = Plan()
    exists = lambda p: os.path.lexists(os.path.join(root, p))
    read = lambda p: open(os.path.join(root, p), encoding="utf-8").read() if os.path.isfile(os.path.join(root, p)) else None
    if is_old_kit(root):
        plan.remove("kit", "the old dev-kit 1.x folder")
    if exists("kit.env"):
        plan.remove("kit.env", "dropped in 2.0; settings live in kit-settings")
    plan.write("kit.pyz", "", "the kit, %s" % VERSION)
    old_lock = lockfile.parse(read("kit.lock"))
    plan.write("kit.lock", lockfile.render({"version": VERSION, "checksum": lockfile.checksum(pyz),
                                            "public-key": public_key or old_lock.get("public-key", ""),
                                            "source": old_lock.get("source", "")}), "which kit judges")
    dirs = code_dirs(root)
    if not exists("kit-settings"):
        checks, suites = [], []
        if exists("package.json"):
            checks.append('check    unit   run="npm test"   queue=standard')
        if exists("pyproject.toml") or exists("setup.py") or exists("tests"):
            checks.append('check    tests  run="python3 -m pytest -q"   queue=standard')
        for d in dirs:
            suites.append("suite    %-10s folders=%s" % (d.rstrip("/"), d))
        plan.write("kit-settings", templates.KIT_SETTINGS.format(
            owner=owner, agent=agent, checks="\n".join(checks) or '# check  unit  run="make test"  queue=standard  suite=app',
            suites="\n".join(suites) or "# suite  app  folders=app/", code_scope=",".join(dirs) or ".",
            ios=templates.IOS_RULES if is_ios(root) else ""), "settings")
    if exists("CLAUDE.md") and not os.path.islink(os.path.join(root, "CLAUDE.md")) and not exists("AGENTS.md"):
        plan.write("AGENTS.md", templates.AGENTS_MD.replace("## Project rules\n", "## Project rules\n\n" + (read("CLAUDE.md") or "")),
                   "rules moved from CLAUDE.md")
        plan.remove("CLAUDE.md", "replaced by a link to AGENTS.md")
        plan.writes["CLAUDE.md@link"] = "AGENTS.md"
    elif not exists("AGENTS.md"):
        plan.write("AGENTS.md", templates.AGENTS_MD, "the one rules file")
        if not exists("CLAUDE.md"):
            plan.writes["CLAUDE.md@link"] = "AGENTS.md"
    if not exists(".gemini/settings.json"):
        plan.write(".gemini/settings.json", json.dumps({"context": {"fileName": "AGENTS.md"}}, indent=2) + "\n", "Gemini reads AGENTS.md")
    for path, text in (("docs/STATUS.md", templates.STATUS_MD), ("PREFLIGHT.md", preflight.preflight_md()),
                       ("docs/GLOSSARY.md", templates.GLOSSARY_MD)):
        if not exists(path):
            plan.write(path, text, "kit doc")
    if exists("docs/BACKLOG.md") and not exists(generate.BACKLOG_DIR):
        plan.write(os.path.join(generate.BACKLOG_ARCHIVE, "legacy-backlog.md"), read("docs/BACKLOG.md") or "",
                   "the hand-kept backlog, kept as is; BACKLOG.md becomes a generated index")
        plan.notes.append("Split the open items of docs/backlog/archive/legacy-backlog.md into tickets with `kit backlog add`.")
    if not exists(generate.OVERVIEW_DIR) and dirs:
        for d in dirs:
            name = generate.slug(d.rstrip("/"))
            plan.write("%s/%s.md" % (generate.OVERVIEW_DIR, name), templates.OVERVIEW_AREA.format(title=d.rstrip("/"), covers=d),
                       "code overview area")
    for keep in (generate.CHANGELOG_DIR + "/.gitkeep", generate.BACKLOG_DIR + "/.gitkeep"):
        if not exists(os.path.dirname(keep)):
            plan.write(keep, "", "per-PR files go here")
    readme = read("README.md")
    if readme is None:
        plan.write("README.md", templates.README_MD.format(name=os.path.basename(os.path.abspath(root)), nodes=mermaid_nodes(dirs)), "README")
    elif "```mermaid" not in readme:
        plan.write("README.md", readme.rstrip("\n") + "\n" + templates.README_DIAGRAM.format(nodes=mermaid_nodes(dirs)),
                   "starter diagram; make it show how the areas connect")
    ignore = read(".gitignore") or ""
    if proofs.EVIDENCE_DIR + "/" not in ignore.split("\n"):
        plan.write(".gitignore", (ignore.rstrip("\n") + "\n" if ignore.strip() else "") + proofs.EVIDENCE_DIR + "/\n",
                   "kit test-drive's evidence stays out of git")
    if not exists(".github/workflows/kit-quick-check.yml"):
        plan.write(".github/workflows/kit-quick-check.yml", templates.QUICK_CHECK_WORKFLOW, "quick check in GitHub Actions")
    settings_text = plan.writes.get("kit-settings") or read("kit-settings") or ""
    settings = load_text(settings_text)
    violations = rules.check_rules(root, [r for r in settings.rows if r.kind in rules.RULE_KINDS], None)
    if violations:
        deadline = deadline or (datetime.date.today() + datetime.timedelta(days=14)).isoformat()
        lines = ["# Owner-only. Migration to-do list: existing violations the Owner accepted item by item, each with a reason.",
                 "# New code cannot add violations. The project is not compliant until this list is empty.",
                 "deadline %s" % deadline]
        seen = set()
        for v in violations:
            if (v.rule_id, v.path) not in seen:
                seen.add((v.rule_id, v.path))
                lines.append('todo rule="%s" file=%s reason="existing before kit install"' % (v.rule_id.replace('"', "'"), v.path))
        plan.write("kit-todo", "\n".join(lines) + "\n", "%d existing violation(s)" % len(seen))
    for path, count, total in hot_files(root):
        plan.notes.append("Hot file: %s changed in %d of the last %d commits; consider one file per PR for it." % (path, count, total))
    plan.notes.append("Install the git hooks in each clone: `python3 kit.pyz install --hooks-only`.")
    if not (public_key or old_lock.get("public-key")):
        plan.notes.append("kit.lock has no public key yet: after `kit host setup`, put the Gatekeeper's public key in it (Owner).")
    return plan


def apply(root: str, plan: Plan, pyz: bytes) -> List[str]:
    touched = []
    for path in plan.removals:
        full = os.path.join(root, path)
        if os.path.isdir(full) and not os.path.islink(full):
            shutil.rmtree(full)
        elif os.path.lexists(full):
            os.unlink(full)
        touched.append(path)
    for path, text in plan.writes.items():
        if path.endswith("@link"):
            link = os.path.join(root, path[:-5])
            if not os.path.lexists(link):
                os.symlink(text, link)
            touched.append(path[:-5])
            continue
        full = os.path.join(root, path)
        os.makedirs(os.path.dirname(full) or ".", exist_ok=True)
        if path == "kit.pyz":
            with open(full, "wb") as handle:
                handle.write(pyz)
        else:
            with open(full, "w", encoding="utf-8") as handle:
                handle.write(text)
        touched.append(path)
    touched += generate.generate(root)
    install_hooks(root)
    return sorted(set(touched))


def install_hooks(root: str) -> List[str]:
    hooks = os.path.join(root, gitutil.out(["rev-parse", "--git-path", "hooks"], cwd=root))
    os.makedirs(hooks, exist_ok=True)
    written = []
    for name, text in (("pre-commit", templates.PRE_COMMIT_HOOK), ("pre-push", templates.PRE_PUSH_HOOK)):
        path = os.path.join(hooks, name)
        if os.path.exists(path):
            with open(path, encoding="utf-8", errors="replace") as handle:
                if "kit.pyz" not in handle.read():
                    os.rename(path, path + ".before-kit")
        with open(path, "w") as handle:
            handle.write(text)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        written.append(path)
    return written


def render(plan: Plan, dry_run: bool) -> str:
    lines = ["kit install%s:" % (" --dry-run (nothing written)" if dry_run else "")]
    lines += ["  %-6s %s" % action for action in plan.actions]
    if plan.notes:
        lines += ["", "Notes:"] + ["  - " + n for n in plan.notes]
    return "\n".join(lines)
