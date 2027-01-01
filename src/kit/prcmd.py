"""`kit pr`: open or update the PR for this branch and do the per-PR chores.

Writes the changelog entry from a one-line summary, writes this branch's overview note for each area whose text it edited,
writes the `session:` line, links plans in docs/plans/, writes the preflight list (the kit's own marks from
`kit marks`, judged with main's kit-settings, plus the agent's judgment lines already made), runs the secret guard,
pushes the branch to the agent's fork and opens or updates the PR. Then, when the author's last `kit test-drive` is
fresh, publishes its evidence: refs/kit/evidence/pr-<n> on the fork and one advisory comment.
"""
import os
import re
from typing import Dict, List, Optional, Tuple

from kit import changelog_cmd, checks, doors, errors, generate, github, gitutil, marks as marksmod, overview, preflight, proofs, secretguard, upgrade, watch
from kit.settings import Settings, load_text

SESSION_ENV = [("claude", "CLAUDE_CODE_SESSION_ID"), ("codex", "CODEX_THREAD_ID"), ("antigravity", "ANTIGRAVITY_CONVERSATION_ID")]
DESCRIPTION = "## ELI10"
TECHNICAL_DETAILS = "## Technical details"
TEST_NOTES = "## Author test notes"
AUTHOR_TITLE = "Agent's `kit test-drive` on %s; advisory, the Runner's evidence comment is the one that counts"
STALE_COMMENT = (proofs.AUTHOR_EVIDENCE_MARKER + "\n### Evidence (Agent's `kit test-drive`; advisory)\n\n"
                 "Stale: the code changed since the last `kit test-drive`, so its evidence no longer describes this PR. "
                 "Run `kit test-drive` again, then `kit pr`.\n")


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


def session_line(explicit: str = "", generated_in: str = "") -> str:
    if explicit:
        return "session: " + explicit
    for tool, env in SESSION_ENV:
        if os.environ.get(env):
            return "session: %s:%s" % (tool, os.environ[env])
    if generated_in:
        return "session: kit:" + gitutil.out(["rev-parse", "HEAD"], cwd=generated_in)
    return "session: unknown (pass --session tool:id so a reviewer can prove it is a fresh session)"


def agent_identity(gh: github.GitHub) -> Dict[str, str]:
    """kit pr acts as the Agent, so its own commits name the Agent, whatever git identity this clone has."""
    email = "%s@users.noreply.github.com" % gh.login
    return {"GIT_AUTHOR_NAME": gh.login, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": gh.login, "GIT_COMMITTER_EMAIL": email}


def commit_paths(root: str, paths: List[str], message: str, identity: Dict[str, str]) -> None:
    gitutil.run(["add", "--"] + paths, cwd=root)
    if gitutil.run(["diff", "--cached", "--quiet"], cwd=root, check=False).returncode != 0:
        gitutil.run(["commit", "-q", "-m", message], cwd=root, env=identity)


def fork_repo(root: str, gh: github.GitHub, repo: str) -> str:
    """The Agent's fork on GitHub (origin), where `kit pr` pushes the branch and its evidence ref."""
    url = gitutil.run(["remote", "get-url", "origin"], cwd=root, check=False).stdout.strip()
    return repo_from_url(url) or "%s/%s" % (gh.login, repo.split("/", 1)[-1])


def publish_author_evidence(root: str, gh: github.GitHub, repo: str, number: int, drive: Optional[Dict[str, object]],
                            fresh: bool) -> Dict[str, object]:
    """The author's evidence on the PR. Fresh: one commit on refs/kit/evidence/pr-<n> pushed to the fork and the
    kit:author-evidence comment. Stale: nothing pushed; an existing comment is rewritten to say so. No summary: nothing.
    Never raises for GitHub or git trouble: returns {error} so the PR still finishes."""
    marker = proofs.AUTHOR_EVIDENCE_MARKER
    if not drive:
        return {}
    try:
        if not fresh:
            if gh.find_comment(repo, number, marker, gh.login):
                gh.upsert_comment(repo, number, marker, STALE_COMMENT)
            return {"stale": True}
        results = list(drive.get("results") or [])

        def push_ref(refspec: str) -> None:
            gitutil.run(["push", "-q", "origin", refspec], cwd=root, env=gh.git_env())

        got = proofs.publish_evidence(root, number, os.path.join(root, proofs.EVIDENCE_DIR), results, "agent", push_ref,
                                      [r["evidence_dir"] for r in results if r.get("evidence_dir")], str(drive.get("head", "")))
        if not got or got.get("error"):
            return got
        fork, commit = fork_repo(root, gh, repo), str(got["commit"])
        text = proofs.render_evidence(results, list(got["files"]), lambda path: github.blob_url(fork, commit, path),
                                      lambda path: gitutil.show(commit, path, cwd=root), marker,
                                      AUTHOR_TITLE % str(drive.get("head", ""))[:7])
        text += proofs.author_summary_line(str(drive.get("head", "")), bool(drive.get("dirty")), commit, results) + "\n"
        comment = gh.upsert_comment(repo, number, marker, text)
        return dict(got, link="[%s](%s)" % (commit[:7], github.tree_url(fork, commit)),
                    comment_url=preflight.comment_url(repo, number, comment))
    except (errors.KitError, OSError) as exc:
        return {"error": "evidence not published: %s" % secretguard.scrub(str(exc))[:300]}


def evidence_note(evidence: Dict[str, object]) -> str:
    if evidence.get("error"):
        return "%s; the PR is open, fix that and run `kit pr` again" % evidence["error"]
    if evidence.get("stale"):
        return "evidence: the last kit test-drive is stale, nothing published; run `kit test-drive` again"
    if evidence.get("commit"):
        return "evidence: pushed %s (%s) to origin and posted the author-evidence comment" % (evidence["ref"], str(evidence["commit"])[:7])
    return ""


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
                   habits: Optional[List[str]] = None, rename: bool = False) -> Tuple[int, bool]:
    """The one place the kit opens or updates a PR. With habits, it refuses a body whose preflight list is incomplete.
    An open PR keeps its title unless rename is set (`kit pr --title`)."""
    if habits is not None:
        problems = preflight.check_body(body, habits)
        if problems:
            raise errors.KitError("the kit will not open a PR with an incomplete preflight list:\n  " + "\n  ".join(problems))
    existing = gh.find_pr(repo, head)
    if existing:
        if rename and title and title != existing.get("title"):
            gh.update_pr(repo, existing["number"], title=title, body=body)
        else:
            gh.update_pr(repo, existing["number"], body=body)
        return existing["number"], True
    return gh.create_pr(repo, head, base, title, body), False


def validate_prose(text: str, values: Dict[str, str]) -> None:
    if secretguard.line_findings(text, values):
        raise errors.KitError("possible secret in the PR text, remove it before posting")
    lines = text.splitlines()
    fence = ""
    for line in lines:
        fence = proofs.fence_after(line, fence)
        if not fence and line.lstrip().startswith("## "):
            raise errors.KitError("use ### for subheadings inside PR text. Kit reserves ## for independent sections")
        if line.lstrip().startswith("session:") or "<!-- kit:" in line:
            raise errors.KitError("leave the section headings, session line and kit markers to `kit pr`")
    if fence:
        raise errors.KitError("close the code fence in the PR text")


def introduction(title: str, summary: str, previous: str, description: Optional[str], technical_details: Optional[str]) -> str:
    """Keep each authored section on updates unless its flag replaces or clears it."""
    lines = previous.strip().splitlines()
    first = lines.pop(0) if lines and not lines[0].startswith(("## ", "<!-- kit:", "session:")) else ""
    headline, _, more = summary.strip().partition("\n")
    parts = [headline or first.strip() or title]
    sections: List[Tuple[str, List[str]]] = [(DESCRIPTION, [])]
    fence = ""
    for line in lines:
        fence = proofs.fence_after(line, fence)
        if not fence:
            if line.startswith("session:") or line == preflight.SECTION:
                break
            if line.startswith(proofs.RUNNER_RESULTS) or line.endswith(proofs.RUNNER_RESULTS):
                continue
            if line.startswith("## "):
                if line != DESCRIPTION:
                    sections.append((TEST_NOTES if line == proofs.TESTING_HEADING else line, []))
                continue
        sections[-1][1].append(line)
    edits = {DESCRIPTION: description if description is not None else more.strip() or None, TECHNICAL_DETAILS: technical_details}
    if technical_details and not any(heading == TECHNICAL_DETAILS for heading, _ in sections):
        sections.append((TECHNICAL_DETAILS, []))
    for heading, content in sections:
        replacement = edits.get(heading)
        text = replacement if replacement is not None else "\n".join(content)
        if text.strip():
            parts.extend([heading, text.strip()])
    return "\n\n".join(parts)


def build_body(title: str, summary: str, session: str, plans: List[str], habits: List[str], previous: str,
               extra_marks: Optional[List[str]] = None, evidence: Optional[List[str]] = None,
               kit_marks: Optional[Dict[str, Tuple[str, str]]] = None, hint_lines: Optional[List[str]] = None,
               kit_made: str = "", description: Optional[str] = None, technical_details: Optional[str] = None,
               evidence_only_pr: bool = False) -> str:
    """The PR body. Its first line is the summary (after the Runner's sign-off link, which an update keeps); an update
    without --summary keeps the open PR's own summary line."""
    agent_marks = preflight.parse_marks(previous)
    agent_marks.update(preflight.parse_marks("\n".join("- " + m for m in extra_marks or [])))
    decided = marksmod.decide(agent_marks, kit_marks or {})
    if kit_made:
        decided = {**preflight.kit_made(habits, kit_made), **decided}
    if evidence_only_pr:
        habits = preflight.pr_habits(habits, decided)
    link, previous = preflight.split_sign_off_link(previous or "")
    intro = introduction(title, summary, previous, description, technical_details)
    parts = ([link, ""] if link else []) + [intro, "", session]
    if plans:
        parts += ["", "Plan: " + ", ".join("[%s](%s)" % (p, p) for p in plans)]
    if evidence and evidence[0] == proofs.TESTING_HEADING:
        parts += ["", proofs.TESTING_HEADING] + proofs.handwritten_evidence(previous)
        for index, line in enumerate(evidence[1:], 1):
            if line.startswith("## "):
                parts.extend(evidence[index:])
                break
            parts.append(line + " " + proofs.AUTHOR_RESULT if line and not line.endswith(proofs.RUNNER_RESULTS) else line)
    elif evidence:
        parts += [""] + evidence
    parts += ["", marksmod.section(habits, decided, hint_lines or [])]
    return "\n".join(parts) + "\n"


def run(root: str, settings: Settings, summary: str = "", title: str = "", session: str = "", gh: Optional[github.GitHub] = None,
        push: bool = True, marks: Optional[List[str]] = None, kit_made: str = "",
        kit_made_paths: Optional[List[str]] = None, features: Optional[List[str]] = None,
        description: Optional[str] = None, technical_details: Optional[str] = None) -> Dict[str, object]:
    values = secretguard.local_values(root)
    for text in (summary, title, description, technical_details):
        if text:
            validate_prose(text, values)
    branch = gitutil.current_branch(root)
    targets = settings.targets()
    if branch in targets or branch == "HEAD":
        raise errors.KitError("you are on %s; make a branch for this change first" % branch)
    upstream = upstream_remote(root)
    fetched = gitutil.run(["fetch", "-q", upstream, targets[0]], cwd=root, check=False)
    base = gitutil.rev("%s/%s" % (upstream, targets[0]), cwd=root) or gitutil.rev(targets[0], cwd=root)
    if not base:
        raise errors.KitError("cannot find %s to compare with; fetch it first" % targets[0])
    if gitutil.out(["rev-list", "--count", "%s..HEAD" % base], cwd=root).strip() == "0":
        raise errors.KitError("no commits on %s ahead of %s; commit your change first" % (branch, targets[0]))
    repo = detect_repo(root, settings)
    gh = gh or github.for_role("agent")
    identity = agent_identity(gh)
    if summary and not changelog_cmd.branch_has_changelog(root, base):
        path = changelog_cmd.changelog_add(root, summary.strip().split("\n")[0])
        commit_paths(root, [path], "Add changelog entry", identity)
    edited = set(gitutil.changed_paths(base, "HEAD", cwd=root))
    if kit_made:
        extra = sorted(p for p in edited if p not in (kit_made_paths or []) and not p.startswith(generate.CHANGELOG_DIR + "/"))
        if extra:
            raise errors.KitError("a PR the kit opens for itself may change only %s, but this branch also changes %s; open it with "
                                  "`kit pr` and report the evidence and any exceptions" % (", ".join(kit_made_paths or []) or "its changelog entry",
                                                                             ", ".join(extra)))
    for area in generate.overview_areas(root):
        if area["file"] in edited:
            path = overview.confirm(root, area["name"])
            commit_paths(root, [path], "Confirm overview for %s" % area["name"], identity)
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
    found = secretguard.scan_range(root, base, "HEAD", values)
    if found:
        raise errors.KitError(secretguard.report(found))
    plans = sorted(p for p in gitutil.changed_paths(base, "HEAD", cwd=root) if p.startswith("docs/plans/") and p.endswith(".md"))
    rename = bool(title)
    title = title or summary.strip().split("\n")[0] or gitutil.out(["log", "--reverse", "--format=%s", "%s..HEAD" % base], cwd=root).split("\n")[0]
    if push:
        gitutil.run(["push", "-q", "-u", "origin", "HEAD:refs/heads/%s" % branch], cwd=root, env=gh.git_env())
    policy = gitutil.show(base, "PREFLIGHT.md", cwd=root)
    habits = preflight.habits_from(policy)
    evidence_only_pr = not kit_made and preflight.evidence_only(policy)
    head = "%s:%s" % (gh.login, branch)
    existing = gh.find_pr(repo, head)
    drive = proofs.load_summary(root)
    fresh = proofs.is_fresh(drive, lambda commit: changed_between(root, commit))
    previous = existing["body"] if existing else ""
    results = ""
    if (existing and fetched.returncode == 0 and existing["base"] == targets[0] and existing.get("base_sha") == base
            and existing["head_sha"] == gitutil.rev("HEAD", cwd=root)):
        gatekeeper = watch.gatekeeper_login(main_settings(root, base))
        if gatekeeper:
            number = existing["number"]
            reports = [c for c in gh.list_comments(repo, number) if github.same_login(c["author"], gatekeeper)
                       and c["body"].lstrip().startswith((proofs.STATUS_MARKER, proofs.EVIDENCE_MARKER))]
            results = proofs.runner_results(repo, gatekeeper, number, {"base": base, "pr_head": existing["head_sha"]},
                                            doors.mark_tampered(gh, repo, reports))
    kit_lines = upgrade.release_lines(root) if edited & set(upgrade.PREFLIGHT_PATHS) else []
    check_habits = habits if kit_made else None
    found = preview(root, base, gh, repo)
    found.named = list(dict.fromkeys(list(features or []) + preflight.named_features("\n".join("- " + m for m in marks or []))
                                     + preflight.named_features(previous)))

    def body_for(evidence_link: str = "", comment_url: str = "", note: Optional[List[str]] = None) -> str:
        found.evidence_posted = bool(evidence_link)
        kit_marks = marksmod.compute(found)
        status, reason = kit_marks.get(marksmod.PROOF, ("", ""))
        if status == "applied" and evidence_link:
            kit_marks[marksmod.PROOF] = (status, "%s: evidence %s" % (reason, evidence_link))
        body = build_body(title, summary, session_line(session, root if kit_made else ""), plans, habits, previous, marks,
                          proofs.body_section(drive, fresh, comment_url) + (note or []) + kit_lines, kit_marks, marksmod.hints(found), kit_made,
                          description, technical_details, evidence_only_pr)
        return proofs.with_runner_results(body, results) if results else body

    body = body_for()
    number, updated = open_or_update(gh, repo, head, targets[0], title, body, check_habits, rename)
    evidence = publish_author_evidence(root, gh, repo, number, drive, fresh) if push else {}
    if evidence.get("link"):
        found.proofs = drive["results"]
        body = body_for(evidence_link=str(evidence["link"]), comment_url=str(evidence["comment_url"]))
        open_or_update(gh, repo, head, targets[0], title, body, check_habits)
    elif evidence.get("error"):
        error = str(evidence["error"])
        body = body_for(note=[error[:1].upper() + error[1:] + ". `kit pr` still opened the PR.", ""])
        open_or_update(gh, repo, head, targets[0], title, body, check_habits)
    unmarked = preflight.check_body(body, habits, evidence_only_pr=evidence_only_pr)
    return {"number": number, "repo": repo, "unmarked": unmarked, "updated": updated, "evidence": evidence_note(evidence)}
