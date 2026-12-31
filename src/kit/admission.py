"""One Owner decision for one new project on a fixed set of existing Runner hosts."""
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import NamedTuple

from kit import audit, doors, enroll, errors, github, gitutil, hosts, launcher, lockfile, preflight, prcmd, rollout, settings
from kit.rollout import require

INTENT = "<!-- kit:enroll-project -->\n"
BRANCH = "kit/enroll-"
ISSUE = "enrollment-issue"


class Plan(NamedTuple):
    source: str
    repo: str
    primary: str
    hosts: list
    bases: dict
    tag: str
    checksum: str

    def validate(self, policy):
        current = policy.option("release-repos").split(",")
        require(self.source == policy.option("release-source") and self.source in current
                and list(self.bases) == current + [self.repo] and len({r.lower() for r in self.bases}) == len(self.bases)
                and all(re.fullmatch(rollout.REPO, r) and re.fullmatch("[0-9a-f]{40}", sha) for r, sha in self.bases.items())
                and self.repo.split("/")[0] == self.source.split("/")[0], "expected one new project in the source organization")
        require(self.hosts == policy.option("release-hosts").split(",") and self.primary in self.hosts
                and all(re.fullmatch(enroll.HOST, h) for h in self.hosts), "choose one of the existing hosts")
        require(doors.RELEASE_TAG.fullmatch(self.tag) and re.fullmatch("sha256:[0-9a-f]{64}", self.checksum),
                "invalid enrollment pin")

    def intent(self):
        return INTENT + "Prepare enrollment of %s on %s.\n\n" % (self.repo, self.primary) + json.dumps(self._asdict())

    def options(self):
        return {"release-source": self.source, "release-repos": ",".join(self.bases), "release-hosts": ",".join(self.hosts)}


def propose(plan, policy, gh):
    plan.validate(policy)
    owner, agent = policy.role_login("owner"), policy.role_login("agent")
    require(gh.login == agent and owner and owner != agent, "use the configured Agent account")
    issue = gh.find_issue(plan.source, doors.ISSUE_TITLE, [agent, owner])
    require(issue, "the existing release issue is required")
    previous = next((c for c in reversed(gh.list_comments(plan.source, issue))
                     if c["author"] == agent and c["body"].startswith(INTENT)), None)
    if not previous or previous["edited"] or previous["body"] != plan.intent():
        gh.add_comment(plan.source, issue, plan.intent())
    return "Wait for the Runner's audited request at https://github.com/%s/issues/%s" % (plan.source, issue)


class Decision(NamedTuple):
    plan: Plan
    issue: int
    request: int
    warning: str
    acknowledgment: str

    @property
    def identity(self):
        return hashlib.sha256(json.dumps(self, separators=(",", ":")).encode()).hexdigest()

    @property
    def branch(self):
        return BRANCH + self.identity

    def answer(self):
        return "kit enroll yes " + self.identity + ("\n" + self.acknowledgment if self.acknowledgment else "")

    def question(self):
        p = self.plan
        return ("### Add %s to automatic Kit updates\n\nPrimary Runner **%s**. Register on **%s** after the signed checks pass."
                "\n\nApprove only the release options in kit-settings on these main commits. No signing keys change.\n\n"
                % (p.repo, p.primary, ", ".join(p.hosts))
                + "\n".join("- %s at %s" % item for item in p.bases.items())
                + "\n\nExisting pin %s (%s). No release is authorized.\n\n" % (p.tag, p.checksum)
                + (self.warning + "\nAcknowledge this exact access for enrollment and verified releases only.\n\n" if self.warning else "")
                + "Reply once from the Owner account with the entire block.\n\n```\n" + self.answer() + "\n```")


def latest(policy, machine, gh, primary_only=False):
    issue = int(policy.option(ISSUE))
    source = policy.option("release-source")
    owner, agent = policy.role_login("owner"), policy.role_login("agent")
    require(owner and agent and len({owner.lower(), agent.lower(), gh.login.lower()}) == 3
            and policy.role_login("gatekeeper", "app") + github.APP_SUFFIX == gh.login, "check enrolled identities")
    comments = gh.list_comments(source, issue)
    intent = next((c for c in reversed(comments) if c["author"] == agent and c["body"].startswith(INTENT)), None)
    if not intent or intent["edited"]:
        return None
    try:
        plan = Plan(**json.loads(intent["body"].splitlines()[-1]))
        if plan.repo in policy.option("release-repos").split(","):
            return None
        plan.validate(policy)
    except (TypeError, ValueError, AttributeError, RecursionError) as exc:
        raise errors.KitError("invalid project enrollment request") from exc
    if primary_only and machine.name() != plan.primary:
        return None
    from kit import releasehost
    require(plan.intent() == intent["body"] and machine.name() in plan.hosts
            and launcher.own_checksum(releasehost.LAUNCHER) == plan.checksum
            and sorted(r.name for r in machine.repos()) == sorted(policy.option("release-repos").split(",")),
            "enrollment request differs from local policy")
    report = audit.run(list(plan.bases), policy, machine, gh)
    expanded = settings.Settings([settings.Row("option", ["release-repos", ",".join(plan.bases)], {}, 0, "enrollment")]
                                 + policy.rows, [])
    audit.release_warning(report, expanded, gh, [])
    require(report["ok"] or report.get("command"), "enrollment blocked by permission audit")
    decision = Decision(plan, issue, intent["id"], report.get("warning", ""), report.get("command", ""))
    question = next((c for c in comments if c["id"] > intent["id"] and c["author"] == gh.login and not c["edited"]
                     and c["body"] == decision.question()), None)
    approved = next((c["id"] for c in comments if question and c["id"] > question["id"] and c["author"] == owner
                     and not c["edited"] and c["body"].strip() == decision.answer()), None)
    return decision, question, approved


def expected(ws, plan, policy):
    base = plan.bases[ws.repo]
    original = ws.show(base, "kit-settings")
    require(original, "missing project settings")
    updated = enroll.policy_text(ws.repo, original, policy, plan.options(), plan.repo)
    require(updated != original, "project has already changed membership")
    return updated.encode()


def exact(ws, plan, revision, contents, candidate=False):
    base = plan.bases[ws.repo]
    if not candidate:
        require(gitutil.out(["rev-parse", revision + "^@"], cwd=ws.git_dir) == base, "wrong enrollment parent")
    require(rollout.changed_paths(ws, base, revision, candidate) == ["kit-settings"]
            and all(gitutil.out(["ls-tree", rev, "--", "kit-settings"], cwd=ws.git_dir).startswith("100644 blob ")
                    for rev in (base, revision)) and gitutil.show_bytes(revision, "kit-settings", cwd=ws.git_dir) == contents,
            "unexpected enrollment change in " + ws.repo)


def inspect_projects(machine, gh, policy, plan):
    from kit import runner
    projects = {}
    keys = {}
    for repo in sorted(plan.bases, key=lambda name: (name != plan.source, name == plan.repo)):
        base = plan.bases[repo]
        ws = runner.Workspace(repo, gh, machine)
        require(gitutil.out(["remote", "get-url", "--all", "origin"], cwd=ws.git_dir) == gh.clone_url(repo)
                and gitutil.out(["remote", "get-url", "--push", "--all", "origin"], cwd=ws.git_dir) == gh.clone_url(repo),
                "unexpected project remote")
        ws.fetch()
        tip = ws.tip()
        require(ws.pin_commit() == tip, "untrusted pin on " + repo)
        lock, data = runner.pinned_kit(ws.git_dir, base, machine.state_dir(), repo)
        require(lock.get("version") == plan.tag and lock.get("checksum") == plan.checksum
                and rollout.upgrade.named_version(data) == plan.tag, "different release in " + repo)
        signers = lockfile.host_keys(lock)
        require(signers, "missing signing keys")
        if repo == plan.repo:
            require(plan.primary in signers and all(name in plan.hosts and keys.get(name) == key for name, key in signers.items()),
                    "new project needs approved signing keys including the primary")
        for name, key in signers.items():
            require(keys.setdefault(name, key) == key, "conflicting signing keys")
        contents = expected(ws, plan, policy)
        if tip != base:
            rollout.certified(ws.git_dir, repo, tip)
            require(gitutil.rev(tip + "^1", cwd=ws.git_dir) == base, "project has moved, request a fresh plan")
            exact(ws, plan, tip + "^2", contents)
            exact(ws, plan, tip, contents, candidate=True)
        projects[repo] = (ws, contents, tip == base)
    return projects


def open_policy(ws, decision, contents):
    p, branch = decision.plan, decision.branch
    base = p.bases[ws.repo]
    require(not ws.gh.closed_branch(ws.repo, branch), "enrollment PR closed, inspect before retry")
    existing = ws.gh.find_pr(ws.repo, branch)
    if existing:
        require(existing["author"] == ws.gh.login and existing["base"] == "main", "conflicting enrollment PR")
        exact(ws, p, existing["head_sha"], contents)
        return existing["number"]
    head = gitutil.rev("refs/remotes/origin/" + branch, cwd=ws.git_dir)
    title = "Include %s in automatic Kit updates" % p.repo
    if not head:
        with ws.worktree("enroll", base) as folder:
            file = Path(folder, "kit-settings")
            require(file.is_file() and not file.is_symlink() and file.stat().st_nlink == 1, "expected regular settings")
            file.write_bytes(contents)
            gitutil.run(["add", "--", "kit-settings"], cwd=folder)
            gitutil.run(["commit", "-q", "-m", title], cwd=folder)
            head = gitutil.rev("HEAD", cwd=folder)
            exact(ws, p, head, contents)
            ws.push(head + ":refs/heads/" + branch)
    exact(ws, p, head, contents)
    rules = ws.show(base, "PREFLIGHT.md")
    habits = preflight.habits_from(rules)
    if preflight.evidence_only(rules):
        habits = preflight.pr_habits(habits, {})
    body = prcmd.build_body(title, title, "session: kit:" + head, [], habits, "",
                            kit_made="release membership only, no project feature change",
                            description="Add one project to the shared list. Its primary Runner is %s. "
                                        "This changes only release options in kit-settings. No signing access changes." % p.primary,
                            technical_details="See the [exact enrollment decision](https://github.com/%s/issues/%d). "
                                              "Compare with git diff %s %s -- kit-settings." % (p.source, decision.issue, base, head))
    return prcmd.open_or_update(ws.gh, ws.repo, branch, "main", title, body, habits)[0]


def approved_change(ws, pr, base):
    from kit import releasehost
    policy = releasehost.local_policy(ws.host)
    require(policy and policy.option(ISSUE), "administrator has not enabled enrollment")
    pending = latest(policy, ws.host, ws.gh)
    require(pending and pending[2], "missing enrollment approval")
    decision = pending[0]
    plan = decision.plan
    require(pr["author"] == ws.gh.login and pr["head_ref"] == decision.branch and ws.target == pr["base"] == "main"
            and plan.bases.get(ws.repo) == base == ws.pin_commit()
            and (ws.repo != plan.repo or ws.host.name() == plan.primary), "wrong enrollment target")
    require(not ws.gh.closed_branch(ws.repo, decision.branch) and
            not any(r["user"] == policy.role_login("owner") and r["state"] in ("CHANGES_REQUESTED", "DISMISSED")
                    for r in ws.gh.reviews(ws.repo, pr["number"])), "Owner review required")
    contents = expected(ws, plan, policy)
    exact(ws, plan, pr["head_sha"], contents)
    return decision, contents


def permit(ws, pr, record, reviews, settings_at_base):
    decision, contents = approved_change(ws, pr, record["base"])
    rollout.require_review(settings_at_base, pr, record, reviews)
    exact(ws, decision.plan, record["tree"], contents, candidate=True)
    return decision


def coordinate(machine, gh, policy):
    from kit import runner
    pending = latest(policy, machine, gh, primary_only=True)
    if not pending:
        return
    decision, question, approval = pending
    plan = decision.plan
    if question and not approval:
        return "waiting for the Owner"
    projects = inspect_projects(machine, gh, policy, plan)
    if not question:
        gh.add_comment(plan.source, decision.issue, decision.question())
        return "waiting for the Owner"
    require(latest(policy, machine, gh) == pending, "project approval changed")
    child = projects[plan.repo][0]
    with child.git_lock():
        child.fetch()
        if projects[plan.repo][2]:
            require(child.tip() == plan.bases[plan.repo], "new project moved, request a fresh plan")
            require(all(r["ok"] for r in runner.advisory_readiness(child, child.settings_at(child.tip()), child.tip())),
                    "new project reviewer not ready")
        registry = hosts.register(child.git_dir, plan.primary, sys.platform, gh.git_env())
        require(hosts.may_take_jobs(registry, plan.primary), "new project already has a different active Runner")
    pending_prs = {}
    for repo, (ws, contents, needed) in projects.items():
        if needed:
            pending_prs[repo] = open_policy(ws, decision, contents)
    marker = "<!-- kit:enrollment %s -->" % decision.identity
    links = ["[%s #%d](https://github.com/%s/pull/%d)" % (name, number, name, number) for name, number in pending_prs.items()]
    status = "Waiting for checks and merges on " + ", ".join(links) if links else "Policy checks passed. Look for each host confirmation."
    if plan.repo in pending_prs:
        result = runner.check_pr(child, machine, pending_prs[plan.repo], True, enrollment=decision)
        if result.get("waiting") or any(not item["ok"] for item in result["checked"]):
            status += "\nThe new project's check or review needs attention. See its PR."
    gh.upsert_comment(plan.source, decision.issue, marker, marker + "\n" + status)
    return status


def poll(ws):
    from kit import releasehost, runner
    policy = releasehost.local_policy(ws.host)
    if not policy or not policy.option(ISSUE) or policy.option("release-source") != ws.repo:
        return
    with runner.job_lock(ws, "enrollment") as acquired:
        if acquired:
            return coordinate(ws.host, ws.gh, policy)


def report_host(ws, registry):
    from kit import releasehost
    policy = releasehost.local_policy(ws.host)
    if not policy or not policy.option(ISSUE):
        return
    identity = next(row.opts["enrolled"] for row in ws.host.repos() if row.name == ws.repo)
    if ws.load_state().get("enrollment_reported") == identity:
        return
    me = ws.host.name()
    require(me in registry["hosts"] and registry.get("state") == "active" and ws.pin_commit() == ws.tip(),
            "waiting for a registered Runner and a trusted pin")
    marker = "<!-- kit:enrollment-host %s %s -->" % (identity, me)
    ws.gh.upsert_comment(policy.option("release-source"), int(policy.option(ISSUE)), marker,
                         marker + "\n%s registered %s. Active Runner is %s." % (me, ws.repo, registry["active"]))
    ws.update_state(lambda state: state.update(enrollment_reported=identity))
