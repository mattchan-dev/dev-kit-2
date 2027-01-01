"""Register one Kit-ready project on existing computers. Membership lives only on the computers."""
import hashlib
import json
import re
from pathlib import Path
from typing import NamedTuple

from kit import audit, doors, github, gitutil, hosts, launcher, lockfile, pinchain, review, rollout, settings
from kit.rollout import require

ISSUE = "enrollment-issue"
INTENT = "<!-- kit:enroll-project -->\n"
QUESTION = "<!-- kit:enroll-question %d -->\n"
QUESTION_ID = re.compile(QUESTION.replace("%d", "([0-9]+)"))
RECEIPT = "<!-- kit:enrolled "
DIGEST = r"[0-9a-f]{64}"


def intact(comment):
    return comment.get("edited") is False and not comment.get("tampered")


def app(policy):
    return policy.role_login("gatekeeper", "app") + github.APP_SUFFIX


def with_repos(policy, repos):
    row = settings.Row("option", ["release-repos", ",".join(sorted(repos))], {}, 0, "Runner registration")
    return settings.Settings([row] + policy.rows, policy.warnings)


def check_identity(project, policy):
    require(project.option("release-source") == policy.option("release-source")
            and all(project.role_login(r) == policy.role_login(r) for r in ("agent", "owner"))
            and app(project) == app(policy), "project release source or roles differ from this computer")


def check_consent(project, policy, repo):
    check_identity(project, policy)
    original = repo in policy.option("release-repos").split(",")
    for key in ("release-repos", "release-hosts"):
        if original or project.first("option", key):
            require(sorted(project.option(key).split(",")) == sorted(policy.option(key).split(",")),
                    repo + " has changed its " + key + " consent")


def local_policy(machine, project, repo=None):
    """An enrolled row can extend only the administrator's original set, on an enabled computer."""
    added = [row for row in machine.repos() if "enrolled" in row.opts]
    if not added:
        return project
    from kit import releasehost
    policy = settings.load(releasehost.POLICY)
    require(policy.option(ISSUE).isdigit() and machine.name() in policy.option("release-hosts").split(",")
            and all(re.fullmatch(DIGEST, row.opts["enrolled"]) and row.opts.get("target") == "main" for row in added),
            "administrator enrollment required")
    original = policy.option("release-repos").split(",")
    names = original + [row.name for row in added]
    require(len(set(n.lower() for n in names)) == len(names) and sorted(names) == sorted(r.name for r in machine.repos()),
            "registered projects differ from local approval")
    if repo is None:
        check_identity(project, policy)
    else:
        require(repo in names, "unregistered release target")
        check_consent(project, policy, repo)
    return with_repos(policy, names)


def receipt(policy, comment):
    if intact(comment) and comment["author"] == app(policy) and comment["body"].startswith(RECEIPT):
        fields = comment["body"].splitlines()[0].split()
        require(len(fields) == 6 and fields[3] in policy.option("release-hosts").split(",")
                and re.fullmatch(DIGEST, fields[2]) and fields[-1] == "-->", "invalid Runner report")
        return fields[3], fields[2], fields[4]


class History(NamedTuple):
    intent: dict
    question: dict
    approval: dict
    started: bool
    pending: set
    reports: dict


def start_text(intent, question, approval):
    return ("<!-- kit:enroll-start %d %d %d -->\nRegistering the project approved in comment %d."
            % (intent, question, approval, approval))


def history(policy, comments):
    """Replay in order. A verified start fixes the decision before any computer can write its row."""
    intent = question = approval = None
    started = uncertain = False
    computers = set(policy.option("release-hosts").split(","))
    pending, reports = set(), {}
    for comment in comments:
        body = comment["body"]
        author = comment["author"]
        if author == policy.role_login("agent") and not pending:
            if not intact(comment):
                uncertain = intent is not None and approval is None
            elif body.startswith(INTENT):
                intent = comment
                question = approval = None
                started = uncertain = False
        elif intent and author == app(policy) and (marker := QUESTION_ID.match(body)):
            request_id = int(marker[1])
            if request_id > intent["id"] and not started and (not approval or request_id < approval["id"]):
                intent = question = approval = None
                pending.clear()
            elif request_id != intent["id"] or (approval and pending != computers):
                continue
            elif not intact(comment):
                if not approval:
                    question = None
            elif not question or body != question["body"]:
                question, approval = comment, None
                started = False
                pending.clear()
        elif question and not approval and author == policy.role_login("owner") and intact(comment):
            answer = body.strip()
            if re.fullmatch(r"kit enroll yes " + DIGEST + r"(?:\nkit acknowledge release-audit " + DIGEST + ")?", answer) \
                    and question["body"].endswith("\n```\n" + answer + "\n```"):
                start = start_text(intent["id"], question["id"], comment["id"])
                if uncertain and not any(c["id"] > comment["id"] and c["author"] == app(policy)
                                         and intact(c) and c["body"] == start for c in comments):
                    continue
                uncertain = False
                approval = comment
                pending = computers.copy()
        elif approval and author == app(policy) and intact(comment) and body == start_text(intent["id"], question["id"], approval["id"]):
            started = True
        report = receipt(policy, comment)
        if report and started and report[1] == approval["body"].split()[3]:
            name, _, projects = report
            reports[name] = projects
            pending.discard(name)
    if uncertain:
        intent = question = None
    return History(intent, question, approval, started, pending, reports)


def confirmed(policy, comments, proposing=None):
    state = history(policy, comments)
    require(not state.pending, "waiting for matching enrollment reports from " + ", ".join(sorted(state.pending)))
    if proposing and state.question and not state.approval:
        existing = read_request(state.intent, policy).repo
        require(existing == proposing, "finish the outstanding request for " + existing + " first")
    if not state.reports:
        return policy
    require(len(set(state.reports.values())) == 1, "Runner project lists disagree")
    return with_repos(policy, next(iter(state.reports.values())).split(","))


def check_scope(machine, project, comments):
    policy = local_policy(machine, project, project.option("release-source"))
    requested = confirmed(project, comments)
    require(sorted(policy.option("release-repos").split(",")) == sorted(requested.option("release-repos").split(",")),
            "local registration differs from Runner reports")
    return policy


class Request(NamedTuple):
    repo: str
    commit: str
    primary: str

    def validate(self, policy):
        require(re.fullmatch(rollout.REPO, self.repo) and self.repo.split("/")[0] == policy.option("release-source").split("/")[0]
                and re.fullmatch("[0-9a-f]{40}", self.commit), "expected a main commit in the source organization")
        require(re.fullmatch("[a-z0-9][a-z0-9-]*", self.primary) and self.primary in policy.option("release-hosts").split(","),
                "choose an existing primary Runner")
        return self

    def body(self):
        return INTENT + "Prepare %s at %s on %s." % self


def latest(policy, comments):
    return history(policy, comments).intent


def propose(policy, gh, repo, primary):
    source = policy.option("release-source")
    agent, owner = policy.role_login("agent"), policy.role_login("owner")
    require(agent == gh.login and owner and agent != owner and re.fullmatch(rollout.REPO, source), "use the configured Agent")
    Request(repo, "0"*40, primary).validate(policy)
    issue = gh.find_issue(source, doors.ISSUE_TITLE, [agent, owner])
    require(issue, "the existing release issue is required")
    comments = gh.list_comments(source, issue)
    request = Request(repo, rollout.remote_ref(gh, repo, "refs/heads/main"), primary).validate(policy)
    previous = latest(policy, comments)
    if previous and intact(previous) and previous["body"] == request.body():
        return "Existing enrollment request for %s at https://github.com/%s/issues/%d" % (repo, source, issue)
    scope = confirmed(policy, comments, proposing=repo)
    require(repo.lower() not in scope.option("release-repos").lower().split(","), "project already registered")
    gh.add_comment(source, issue, request.body())
    return "Check the Runner's enrollment request for %s at https://github.com/%s/issues/%d" % (repo, source, issue)


class Decision(NamedTuple):
    source: str
    issue: int
    intent: int
    project: Request
    repos: list
    computers: list
    tag: str
    checksum: str
    warning: str
    acknowledgment: str

    @property
    def identity(self):
        return hashlib.sha256(json.dumps(self, separators=(",", ":")).encode()).hexdigest()

    def answer(self):
        return "kit enroll yes " + self.identity + ("\n" + self.acknowledgment if self.acknowledgment else "")

    def question(self):
        return (QUESTION % self.intent + "### Register %s on %s\n\nPrimary Runner **%s**. Main commit %s.\n\n"
                "Use the installed %s (%s). Include this project in future release requests alongside %s. "
                "No existing project changes. This does not authorize a release.\n\n" %
                (self.project.repo, ", ".join(self.computers), self.project.primary, self.project.commit,
                 self.tag, self.checksum, ", ".join(self.repos))
                + (self.warning + "\nAcknowledge this access for enrollment and verified Kit releases only.\n\n" if self.warning else "")
                + "Reply once with the entire block. Wait for a registration report from each computer.\n\n```\n"
                + self.answer() + "\n```")


def read_request(intent, policy):
    match = re.fullmatch(re.escape(INTENT) + r"Prepare (\S+) at (\S+) on (\S+)\.", intent["body"])
    require(match and intact(intent), "invalid or edited enrollment request")
    return Request(*match.groups()).validate(policy)


def decision_for(policy, machine, intent, warning, acknowledgment):
    from kit import releasehost
    project = read_request(intent, policy)
    names = sorted(r.name for r in machine.repos())
    computers = sorted(policy.option("release-hosts").split(","))
    source = policy.option("release-source")
    require(sorted(policy.option("release-repos").split(",")) == names and source in names and machine.name() in computers
            and project.repo.lower() not in {name.lower() for name in names}, "expected one new project on existing computers")
    require(len({policy.role_login("agent").lower(), policy.role_login("owner").lower(), app(policy).lower()}) == 3
            and policy.role_login("owner") and policy.role_login("agent") and policy.role_login("gatekeeper", "app"),
            "check the administrator-approved identities")
    data = Path(releasehost.LAUNCHER).read_bytes()
    tag = launcher.version_of(data)
    require(doors.RELEASE_TAG.fullmatch(tag), "expected an installed release")
    return Decision(source, int(policy.option(ISSUE)), intent["id"], project, names, computers, tag,
                    lockfile.checksum(data), warning, acknowledgment)


def replies(decision, policy, comments):
    state = history(policy, comments)
    if not state.question or state.question["body"] != decision.question():
        return None, None
    return state.question["id"], state.approval["id"] if state.approval else None


def primary_registered(decision, policy, comments, approval):
    names = ",".join(sorted(decision.repos + [decision.project.repo]))
    expected = (decision.project.primary, decision.identity, names)
    return any(c["id"] > approval and receipt(policy, c) == expected for c in comments)


def check_project(machine, gh, decision):
    """Read Git objects as Gatekeeper. Never invoke new project tools or a project-supplied launcher."""
    from kit import releasehost, runner
    project = decision.project
    source = runner.Workspace(decision.source, gh, machine)
    source.fetch()
    trusted = source.host_keys(source.pin_commit())
    ws = runner.Workspace(project.repo, gh, machine)
    require(gitutil.out(["remote", "get-url", "--all", "origin"], cwd=ws.git_dir) == gh.clone_url(project.repo),
            "unexpected enrollment remote")
    ws.fetch()
    tip = ws.tip()
    require(tip == project.commit and ws.pin_commit() == tip, "project main moved or untrusted, verify the enrollment commit")
    if tip != pinchain.first_kit_commit(ws.git_dir, tip):
        rollout.certified(ws.git_dir, project.repo, tip)
    target = ws.settings_at(tip)
    check_consent(target, settings.load(releasehost.POLICY), project.repo)
    require(target.option("repo", project.repo) == project.repo and "main" in target.targets()
            and review.reviewers(target), "check project name, target and reviewer")
    lock, data = runner.pinned_kit(ws.git_dir, tip, machine.state_dir(), project.repo)
    require(lock.get("version") == decision.tag and lockfile.checksum(data) == decision.checksum,
            "the project must pin the installed release")
    keys = lockfile.host_keys(lock)
    require(project.primary in keys and all(h in decision.computers and trusted.get(h) == k for h, k in keys.items()),
            "use approved signing keys including the primary")
    with ws.git_lock():
        registry, _ = hosts.load(ws.git_dir, gh.git_env())
    require(not registry["active"] or hosts.may_take_jobs(registry, project.primary), "different active Runner")
    return hosts.may_take_jobs(registry, project.primary)


def probe(machine, gh, policy):
    """The existing scheduled unprivileged probe also prepares and rechecks enrollment."""
    from kit import releasehost
    source, issue = policy.option("release-source"), int(policy.option(ISSUE))
    require(app(policy) == gh.login, "unexpected Gatekeeper")
    comments = gh.list_comments(source, issue)
    intent = latest(policy, comments)
    if not intent or not intact(intent):
        return None
    project = read_request(intent, policy)
    row = next((r for r in machine.repos() if r.name == project.repo), None)
    if row:
        if row.opts.get("enrolled"):
            report(machine, gh, policy, project, row.opts["enrolled"], comments)
        return None
    tags = doors.release_numbers(gh.list_tags(source, "release-"))
    if tags and launcher.version_of(Path(releasehost.LAUNCHER).read_bytes()) != "release-%d" % tags[-1]:
        return None
    names = policy.option("release-repos").split(",") + [project.repo]
    access = audit.run(names, policy, machine, gh)
    audit.release_warning(access, with_repos(policy, names), gh, [])
    require(access["ok"] or access.get("command"), "enrollment blocked by permission audit")
    decision = decision_for(policy, machine, intent, access.get("warning", ""), access.get("command", ""))
    question, approval = replies(decision, policy, comments)
    if not approval and (question or machine.name() != project.primary):
        return None
    active = check_project(machine, gh, decision)
    if not question:
        if latest(policy, gh.list_comments(source, issue)) == intent:
            gh.add_comment(source, issue, decision.question())
        return None
    if machine.name() != project.primary and not (active and primary_registered(decision, policy, comments, approval)):
        return {}
    releasehost.reconcile_jobs(repair=False)
    if not history(policy, comments).started:
        require(machine.name() == project.primary, "waiting for the primary to start registration")
        gh.add_comment(source, issue, start_text(intent["id"], question, approval))
        fresh = gh.list_comments(source, issue)
        require(history(policy, fresh).started and replies(decision, policy, fresh) == (question, approval),
                "enrollment approval changed before registration")
    return dict(enrollment=decision.identity, warning=decision.warning, acknowledgment=decision.acknowledgment,
                question=question, approval=approval)


def report(machine, gh, policy, project, identity, comments):
    from kit import runner
    name = machine.name()
    marker = RECEIPT + "%s %s %s -->" % (identity, name, policy.option("release-repos"))
    if any(c["author"] == gh.login and intact(c) and c["body"].startswith(marker) for c in comments):
        return
    ws = runner.Workspace(project.repo, gh, machine)
    with ws.git_lock():
        registry, _ = hosts.load(ws.git_dir, gh.git_env())
    if name in registry["hosts"] and hosts.may_take_jobs(registry, project.primary):
        gh.add_comment(policy.option("release-source"), int(policy.option(ISSUE)),
                       marker + "\n%s registered %s. Primary Runner is %s." % (name, project.repo, project.primary))
