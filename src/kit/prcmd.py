"""`kit pr`: open or update the PR for this branch and do the per-PR chores.

Writes the changelog entry from a one-line summary, refreshes the overview fingerprints of areas this branch edited,
writes the `session:` line, links plans in docs/plans/, writes the preflight list (the kit's own marks from
`kit marks`, judged with main's kit-settings, plus the agent's judgment lines already made), runs the secret guard,
pushes the branch to the agent's fork and opens or updates the PR.
"""
import os
import re
from typing import Dict, List, Optional, Tuple

from kit import changelog_cmd, errors, generate, github, gitutil, marks as marksmod, overview, preflight, proofs, secretguard
from kit.settings import Settings, load_text

SESSION_ENV = [("claude", "CLAUDE_CODE_SESSION_ID"), ("codex", "CODEX_THREAD_ID"), ("antigravity", "ANTIGRAVITY_CONVERSATION_ID")]


def repo_from_url(url: str) -> str:
    match = re.search(r"github\.com[:/]+([^/]+/[^/]+?)(?:\.git)?/?$", url)
    return match.group(1) if match else ""


def upstream_remote(root: str) -> str:
    remotes = gitutil.out(["remote"], cwd=root).split()
    return "upstream" if "upstream" in remotes else "origin"


def detect_repo(root: str, settings: Settings) -> str:
    explicit = os.environ.get("KIT_REPO") or settings.option("repo")
    if explicit:
        return explicit
    url = gitutil.out(["remote", "get-url", upstream_remote(root)], cwd=root)
    repo = repo_from_url(url)
    if not repo:
        raise errors.KitError("cannot tell which GitHub repo this is; add `option repo <org>/<name>` to kit-settings")
    return repo


def session_line(explicit: str = "") -> str:
    if explicit:
        return "session: " + explicit
    for tool, env in SESSION_ENV:
        if os.environ.get(env):
            return "session: %s:%s" % (tool, os.environ[env])
    return "session: unknown (pass --session tool:id so a reviewer can prove it is a fresh session)"


def commit_paths(root: str, paths: List[str], message: str) -> None:
    gitutil.run(["add", "--"] + paths, cwd=root)
    if gitutil.run(["diff", "--cached", "--quiet"], cwd=root, check=False).returncode != 0:
        gitutil.run(["commit", "-q", "-m", message], cwd=root)


def changed_between(root: str, commit: str) -> Optional[List[str]]:
    proc = gitutil.run(["diff", "--name-only", commit, "HEAD"], cwd=root, check=False)
    return proc.stdout.split() if proc.returncode == 0 else None


def main_settings(root: str, base: str) -> Settings:
    """kit-settings as main has it: the marks are judged by main's rows, never the branch's own."""
    return load_text(gitutil.show(base, "kit-settings", cwd=root) or "", "kit-settings on main")


def preview(root: str, base: str, gh: Optional[github.GitHub] = None, repo: str = "") -> marksmod.Evidence:
    """The evidence for `kit marks` on this branch: git, main's rows, the author's own test-drive, the doors issue."""
    settings = main_settings(root, base)
    evidence = marksmod.from_git(root, base, "HEAD", settings)
    drive = proofs.load_summary(root)
    if proofs.is_fresh(drive, lambda commit: changed_between(root, commit)):
        evidence.proofs = (drive or {}).get("results") or []
        evidence.evidence_posted = bool(evidence.proofs)
    if gh is not None and repo and evidence.one_way_rows:
        evidence.doors = marksmod.door_requests(gh, repo, settings, root, base, "HEAD")
    return evidence


def open_or_update(gh: github.GitHub, repo: str, head: str, base: str, title: str, body: str,
                   habits: Optional[List[str]] = None) -> Tuple[int, bool]:
    """The one place the kit opens or updates a PR. With habits, it refuses a body whose preflight list is incomplete."""
    if habits is not None:
        problems = preflight.check_body(body, habits)
        if problems:
            raise errors.KitError("the kit will not open a PR with an incomplete preflight list:\n  " + "\n  ".join(problems))
    existing = gh.find_pr(repo, head)
    if existing:
        gh.update_pr(repo, existing["number"], body=body)
        return existing["number"], True
    return gh.create_pr(repo, head, base, title, body), False


def build_body(title: str, summary: str, session: str, plans: List[str], habits: List[str], previous: str,
               extra_marks: Optional[List[str]] = None, evidence: Optional[List[str]] = None,
               kit_marks: Optional[Dict[str, Tuple[str, str]]] = None, hint_lines: Optional[List[str]] = None,
               kit_made: str = "") -> str:
    agent_marks = preflight.kit_made(habits, kit_made) if kit_made else {}
    agent_marks.update(preflight.parse_marks(previous))
    agent_marks.update(preflight.parse_marks("\n".join("- " + m for m in extra_marks or [])))
    decided = marksmod.decide(agent_marks, kit_marks or {})
    parts = [summary or title, "", session]
    if plans:
        parts += ["", "Plan: " + ", ".join("[%s](%s)" % (p, p) for p in plans)]
    if evidence:
        parts += [""] + evidence
    parts += ["", marksmod.section(habits, decided, hint_lines or [])]
    return "\n".join(parts) + "\n"


def run(root: str, settings: Settings, summary: str = "", title: str = "", session: str = "", gh: Optional[github.GitHub] = None,
        push: bool = True, marks: Optional[List[str]] = None, kit_made: str = "",
        kit_made_paths: Optional[List[str]] = None) -> Dict[str, object]:
    branch = gitutil.current_branch(root)
    targets = settings.targets()
    if branch in targets or branch == "HEAD":
        raise errors.KitError("you are on %s; make a branch for this change first" % branch)
    upstream = upstream_remote(root)
    gitutil.run(["fetch", "-q", upstream, targets[0]], cwd=root, check=False)
    base = gitutil.rev("%s/%s" % (upstream, targets[0]), cwd=root) or gitutil.rev(targets[0], cwd=root)
    if not base:
        raise errors.KitError("cannot find %s to compare with; fetch it first" % targets[0])
    if summary and not changelog_cmd.branch_has_changelog(root, base):
        path = changelog_cmd.changelog_add(root, summary)
        commit_paths(root, [path], "Add changelog entry")
    edited = set(gitutil.changed_paths(base, "HEAD", cwd=root))
    if kit_made:
        extra = sorted(p for p in edited if p not in (kit_made_paths or []) and not p.startswith(generate.CHANGELOG_DIR + "/"))
        if extra:
            raise errors.KitError("a PR the kit opens for itself may change only %s, but this branch also changes %s; open it with "
                                  "`kit pr` and mark each habit yourself" % (", ".join(kit_made_paths or []) or "its changelog entry",
                                                                             ", ".join(extra)))
    for area in generate.overview_areas(root):
        if area["file"] in edited:
            overview.confirm(root, area["name"])
            commit_paths(root, [area["file"]], "Refresh overview fingerprint for %s" % area["name"])
    found = secretguard.scan_range(root, base, "HEAD", secretguard.local_values(root))
    if found:
        raise errors.KitError(secretguard.report(found))
    plans = sorted(p for p in gitutil.changed_paths(base, "HEAD", cwd=root) if p.startswith("docs/plans/") and p.endswith(".md"))
    repo = detect_repo(root, settings)
    gh = gh or github.for_role("agent")
    if push:
        gitutil.run(["push", "-q", "-u", "origin", "HEAD:refs/heads/%s" % branch], cwd=root, env=gh.git_env())
    title = title or gitutil.out(["log", "-1", "--format=%s"], cwd=root)
    habits = preflight.habits_from(gitutil.show(base, "PREFLIGHT.md", cwd=root))
    head = "%s:%s" % (gh.login, branch)
    existing = gh.find_pr(repo, head)
    drive = proofs.load_summary(root)
    fresh = proofs.is_fresh(drive, lambda commit: changed_between(root, commit))
    found = preview(root, base, gh, repo)
    body = build_body(title, summary, session_line(session), plans, habits, existing["body"] if existing else "", marks,
                      proofs.body_section(drive, fresh), marksmod.compute(found), marksmod.hints(found), kit_made)
    number, updated = open_or_update(gh, repo, head, targets[0], title, body, habits if kit_made else None)
    unmarked = preflight.check_body(body, habits)
    return {"number": number, "repo": repo, "unmarked": unmarked, "updated": updated}
