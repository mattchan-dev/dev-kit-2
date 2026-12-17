"""`kit pr`: open or update the PR for this branch and do the per-PR chores.

Writes the changelog entry from a one-line summary, writes this branch's overview note for each area whose text it edited,
writes the `session:` line, links plans in docs/plans/, writes the preflight list (keeping marks already made),
runs the secret guard, pushes the branch to the agent's fork and opens or updates the PR.
"""
import os
import re
from typing import Dict, List, Optional, Tuple

from kit import changelog_cmd, checks, errors, generate, github, gitutil, overview, preflight, proofs, secretguard
from kit.settings import Settings

SESSION_ENV = [("claude", "CLAUDE_CODE_SESSION_ID"), ("codex", "CODEX_THREAD_ID"), ("antigravity", "ANTIGRAVITY_CONVERSATION_ID")]
PEER_REVIEW = preflight.norm("Peer review (fresh session)")
PEER_REVIEW_BY_GATEKEEPER = ("applied", "the Gatekeeper runs a fresh-session review after the full check (kit peer-review)")
PEER_REVIEW_NO_ROWS = ("skipped", "kit-settings has no reviewer rows yet")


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


def build_body(title: str, summary: str, session: str, plans: List[str], habits: List[str], previous: str,
               extra_marks: Optional[List[str]] = None, evidence: Optional[List[str]] = None,
               proofs_ok: Optional[List[str]] = None, has_reviewers: bool = False) -> str:
    """proofs_ok: the features the author's fresh test-drive shows working; the Feature proof mark names them."""
    marks = preflight.parse_marks(previous)
    marks.update(preflight.parse_marks("\n".join("- " + m for m in extra_marks or [])))
    decided: Dict[str, Tuple[str, str]] = {PEER_REVIEW: PEER_REVIEW_BY_GATEKEEPER if has_reviewers else PEER_REVIEW_NO_ROWS}
    if plans:
        decided[preflight.norm("Plan first")] = ("applied", "plan: " + ", ".join(plans))
    if proofs_ok:
        decided[preflight.norm(preflight.FEATURE_PROOF)] = ("applied", "kit test-drive on this commit: %s work" % ", ".join(proofs_ok))
    decided.update({k: v for k, v in marks.items()})
    parts = [summary or title, "", session]
    if plans:
        parts += ["", "Plan: " + ", ".join("[%s](%s)" % (p, p) for p in plans)]
    if evidence:
        parts += [""] + evidence
    parts += ["", preflight.template(habits, decided)]
    return "\n".join(parts) + "\n"


def run(root: str, settings: Settings, summary: str = "", title: str = "", session: str = "", gh: Optional[github.GitHub] = None,
        push: bool = True, marks: Optional[List[str]] = None, features: Optional[List[str]] = None) -> Dict[str, object]:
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
    for area in generate.overview_areas(root):
        if area["file"] in edited:
            path = overview.confirm(root, area["name"])
            commit_paths(root, [path], "Confirm overview for %s" % area["name"])
    known = [p.name for p in proofs.all_proofs(settings)]
    unknown = [n for n in features or [] if n not in known]
    if unknown:
        raise errors.KitError("no feature or property named %s; kit-settings has: %s"
                              % (", ".join('"%s"' % n for n in unknown), ", ".join('"%s"' % n for n in known) or "none"))
    if features:
        drove = checks.run_builtin("proofs", checks.Context(root, settings, base=None, role="agent", only=list(features)))
        if not drove.ok:
            raise errors.KitError("the proof of a feature this PR names does not work yet, so the PR was not updated:\n"
                                  + "\n".join(drove.lines))
        marks = list(marks or []) + [preflight.feature_mark(list(features))]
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
    existing = gh.find_pr(repo, "%s:%s" % (gh.login, branch))
    drive = proofs.load_summary(root)
    fresh = proofs.is_fresh(drive, lambda commit: changed_between(root, commit))
    body = build_body(title, summary, session_line(session), plans, habits, existing["body"] if existing else "", marks,
                      proofs.body_section(drive, fresh), proofs.working_features(drive, fresh), bool(settings.of("reviewer")))
    if existing:
        gh.update_pr(repo, existing["number"], body=body)
        number = existing["number"]
    else:
        number = gh.create_pr(repo, "%s:%s" % (gh.login, branch), targets[0], title, body)
    unmarked = preflight.check_body(body, habits)
    return {"number": number, "repo": repo, "unmarked": unmarked, "updated": bool(existing)}
