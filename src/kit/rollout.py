"""A single Owner decision for an immutable Kit release and its exact downstream pins."""
import hashlib
import json
import os
import re
from typing import NamedTuple, Tuple

from kit import certs, doors, errors, generate, gitutil, lockfile, marks, preflight, prcmd, review, upgrade

MARKER = "<!-- kit:rollout "
BRANCH = "kit/release-pin-"
REPO = r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9][A-Za-z0-9._-]*"


def require(condition, message):
    if not condition:
        raise errors.KitError("release: " + message)


class Release(NamedTuple):
    source: str
    commit: str
    tag: str
    checksum: str
    repos: Tuple[str, ...]
    hosts: Tuple[str, ...]

    def validate(self):
        require(re.fullmatch(REPO, self.source) and self.source in self.repos, "missing release repository")
        require(re.fullmatch("[0-9a-f]{40}", self.commit) and doors.RELEASE_TAG.fullmatch(self.tag), "invalid commit or tag")
        require(re.fullmatch("sha256:[0-9a-f]{64}", self.checksum), "invalid checksum")
        for names, pattern in ((self.repos, REPO), (self.hosts, r"[a-z0-9][a-z0-9-]*")):
            require(names and tuple(sorted(set(names))) == names and all(re.fullmatch(pattern, n) for n in names),
                    "invalid or duplicate repository or host")
        return self

    @property
    def identity(self):
        return hashlib.sha256(json.dumps(self, separators=(",", ":")).encode()).hexdigest()

    @property
    def branch(self):
        return BRANCH + self.tag

    def request(self):
        self.validate()
        return (MARKER + self.identity + " -->\n" + doors.tag_request_text(self.tag, self.commit, self.checksum).split("\n", 1)[0]
                + "\n### Release %s from %s\n\nCommit `%s`\n\nArtifact `%s`\n\n" %
                (self.tag, self.source, self.commit, self.checksum)
                + "Publish the matching build and authorize only certified Kit pins in " + ", ".join(self.repos)
                + ". After all pins merge, update the launcher and enrolled jobs on " + ", ".join(self.hosts)
                + ". Ordinary PRs stay unchanged.\n\nReply once with `kit door yes " + self.identity + "`.")

    @classmethod
    def from_settings(cls, settings, commit, tag, checksum):
        return cls(settings.option("release-source"), commit, tag, checksum,
                   tuple(sorted(settings.option("release-repos").split(","))),
                   tuple(sorted(settings.option("release-hosts").split(",")))).validate()

    def verify(self, data):
        require(lockfile.checksum(data) == self.checksum and upgrade.named_version(data) == self.tag,
                "artifact does not match the approved version and SHA-256")
        return data


def certified(folder, repo, commit):
    tree = gitutil.rev(commit + "^{tree}", cwd=folder)
    parents = gitutil.out(["rev-list", "--parents", "-1", commit], cwd=folder).split()[1:]
    require(len(parents) == 2, repo + " needs a certified merge")
    keys = lockfile.host_keys(lockfile.parse(gitutil.show(parents[0], "kit.lock", cwd=folder)))
    ok, why, cert = certs.verify_tree(folder, tree, keys, "main")
    require(ok and cert["repo"] == repo and cert["candidate_commit"] == commit and
            [cert["base"], cert["pr_head"]] == parents, repo + " needs an exact full-check certificate (" + why + ")")


def request(root, settings, gh, tag, commit, checksum):
    from kit import enrollment
    plan = Release.from_settings(settings, commit, tag, checksum)
    row = doors.door_rows(settings).get(doors.RELEASE_DOOR)
    require(row and doors.kind_of(row) == "one-way", "the release-tag door is not enabled")
    agent, owner = settings.role_login("agent"), settings.role_login("owner")
    require(gh.login == agent and owner and owner != agent and plan.source == prcmd.detect_repo(root, settings),
            "run from the release source as the Agent")
    issue = gh.find_issue(plan.source, doors.ISSUE_TITLE, [agent, owner]) or gh.open_issue(
        plan.source, doors.ISSUE_TITLE, "Approve each exact release separately.")
    comments = gh.list_comments(plan.source, issue)
    plan = Release.from_settings(enrollment.confirmed(settings, comments), commit, tag, checksum)
    body = plan.request()
    if not any(c["author"] == agent and not c.get("edited") and c["body"] == body
               for c in comments):
        gh.add_comment(plan.source, issue, body)
    return "https://github.com/%s/issues/%d  Owner reply: kit door yes %s" % (plan.source, issue, plan.identity)


def authorized(settings, comments):
    owner, agent = settings.role_login("owner"), settings.role_login("agent")
    if not owner or not agent or agent == owner:
        return
    for index in reversed(range(len(comments))):
        item = comments[index]
        body = item["body"]
        if item["author"] != agent or item.get("edited") or not body.startswith(MARKER):
            continue
        match = doors.TAG_REQUEST.search(body)
        checksum = re.search(r"sha256:[0-9a-f]{64}", body)
        if not match or not checksum:
            continue
        plan = Release.from_settings(settings, match["commit"], match["tag"], checksum.group())
        if body != plan.request():
            continue
        for reply in comments[index + 1:]:
            if reply["author"] == owner and not reply.get("edited") and reply["body"].strip() == "kit door yes " + plan.identity:
                yield plan, item["id"], reply["id"]
                break


def tag_approved(ws, settings, comments, issue, tip):
    if settings.option("release-source") != ws.repo:
        return []
    from kit import enrollment
    original = settings
    settings = enrollment.check_scope(ws.host, original, comments)
    intents = {c["body"] for c in comments if c["author"] == ws.gh.login and not c.get("edited")}
    def started_first(item):
        return "<!-- kit:release-start %d %d -->" % item[1:] not in intents
    for plan, request_id, approval_id in sorted(authorized(settings, comments), key=started_first):
        if any(c["author"] == ws.gh.login and doors.TAG_RESULT.search(c["body"]) and
               doors.TAG_RESULT.search(c["body"])["request"] == str(request_id) for c in comments):
            continue
        tags = doors.release_numbers(ws.gh.list_tags(ws.repo, "release-"))
        intent = "<!-- kit:release-start %d %d -->" % (request_id, approval_id)
        started = intent in intents
        latest = tags[-1] if tags else 0
        number = upgrade.release_number(plan.tag)
        if started and number == latest and remote_ref(ws.gh, ws.repo, "refs/tags/" + plan.tag) == plan.commit:
            certified(ws.git_dir, ws.repo, plan.commit)
        else:
            if plan.commit != tip:
                continue
            require(number == latest + 1, "tag already exists or is out of order")
            require(ws.pin_commit() == tip, "source outside the trusted pin history")
            certified(ws.git_dir, ws.repo, tip)
            if not started:
                ws.gh.add_comment(ws.repo, issue, intent)
            fresh = ws.gh.list_comments(ws.repo, issue)
            enrollment.check_scope(ws.host, original, fresh)
            require((plan, request_id, approval_id) in authorized(settings, fresh), "release approval withdrawn")
            require(remote_ref(ws.gh, ws.repo, "refs/heads/main") == tip, "main moved before tagging")
            ws.gh.create_tag(ws.repo, plan.tag, tip)
        decision = dict(request=request_id, used=approval_id, tag=plan.tag, commit=plan.commit, ok=True, why="exact release approval")
        ws.gh.add_comment(ws.repo, issue, doors.tag_result_text(decision))
        return [decision]
    return []


def remote_ref(gh, repo, ref):
    lines = gitutil.out(["ls-remote", "--refs", gh.clone_url(repo), ref], env=gh.git_env()).splitlines()
    return lines[0].split()[0] if len(lines) == 1 else ""


def published(gh, settings, host, repo, *, bootstrap=False):
    from kit import enrollment
    source = settings.option("release-source")
    if not source:
        return None
    registered = {row.name for row in host.repos()}
    require(re.fullmatch(REPO, source) and source in registered and repo in registered, "unregistered release target")
    issue = gh.find_issue(source, doors.ISSUE_TITLE, [settings.role_login("agent"), settings.role_login("owner")])
    if not issue:
        return None
    comments = gh.list_comments(source, issue)
    settings = enrollment.local_policy(host, settings, None if bootstrap else repo)
    for plan, request_id, approval_id in authorized(settings, comments):
        require(repo in plan.repos and host.name() in plan.hosts, "target outside approved scope")
        marker = "<!-- kit:tag-result %d %d created -->" % (request_id, approval_id)
        if not any(c["author"] == gh.login and not c.get("edited") and c["body"].startswith(marker) for c in comments):
            continue
        numbers = doors.release_numbers(gh.list_tags(source, "release-"))
        if not numbers or upgrade.release_number(plan.tag) != numbers[-1]:
            return None
        require(remote_ref(gh, source, "refs/tags/" + plan.tag) == plan.commit, "release tag moved")
        return plan
    return None


def artifact(plan):
    return plan.verify(upgrade.fetch("https://github.com/%s/releases/download" % plan.source, plan.tag))


def lock_after(original, plan):
    values = lockfile.parse(original)
    require(all(sum(line.partition("=")[0].strip() == key for line in original.splitlines()) == 1 and
                any(line.startswith(key + "=") for line in original.splitlines())
                for key in ("checksum", "version")), "nonstandard kit.lock requires manual review")
    require(0 < upgrade.release_number(values["version"]) < upgrade.release_number(plan.tag), "not an upgrade")
    return re.sub(r"^(version|checksum)=.*$", lambda m: m[1] + "=" + (plan.tag if m[1] == "version" else plan.checksum),
                  original, flags=re.M)


def matching_files(ws, base, tree, plan, candidate=False):
    paths = gitutil.out(["diff", "--ignore-submodules=none", "--no-renames", "--name-only", base, tree], cwd=ws.git_dir).splitlines()
    housekeeping = {"AGENTS.md", "docs/STATUS.md"}
    if candidate and housekeeping.intersection(paths):
        with ws.worktree("release-docs", base) as folder:
            generate.generate(folder, ws.settings_at(base), fold_notes=True)
            gitutil.run(["add", "--", "AGENTS.md", "docs/STATUS.md"], cwd=folder)
            expected = gitutil.out(["write-tree"], cwd=folder)
            paths = gitutil.out(["diff", "--ignore-submodules=none", "--no-renames", "--name-only", expected, tree], cwd=ws.git_dir).splitlines()
    require(paths == ["kit.lock", "kit.pyz"], "unexpected files in release pin")
    for path in paths:
        modes = [gitutil.out(["ls-tree", revision, "--", path], cwd=ws.git_dir).split()[0] for revision in (base, tree)]
        require(modes[0] == modes[1] and modes[0] in ("100644", "100755"), "unexpected file mode")
    expected = lock_after(ws.show(base, "kit.lock"), plan)
    require(gitutil.show_bytes(tree, "kit.lock", cwd=ws.git_dir) == expected.encode(), "unexpected lock contents")
    plan.verify(gitutil.show_bytes(tree, "kit.pyz", cwd=ws.git_dir) or b"")


def verify_branch(ws, base, head, plan):
    parents = gitutil.out(["rev-list", "--parents", "-1", head], cwd=ws.git_dir).split()[1:]
    require(len(parents) == 1 and gitutil.run(["merge-base", "--is-ancestor", parents[0], base],
                                            cwd=ws.git_dir, check=False).returncode == 0, "unexpected pin ancestry")
    matching_files(ws, parents[0], head, plan)


def pin(ws, settings, plan, readiness=()):
    base = ws.tip()
    lock = lockfile.parse(ws.show(base, "kit.lock"))
    if lock.get("version") == plan.tag:
        require(ws.pin_commit() == base, "uncertified target")
        certified(ws.git_dir, ws.repo, base)
        plan.verify(gitutil.show_bytes(base, "kit.pyz", cwd=ws.git_dir) or b"")
        require(lock.get("checksum") == plan.checksum, "conflicting pin for " + plan.tag)
        return "pinned"
    require(ws.pin_commit() == base and ws.target == "main", "target is not the followed pin")
    require(all(r["ok"] for r in readiness), "reviewer readiness failed")
    require(review.reviewers(settings), "no configured reviewer")
    require(ws.repo in plan.repos and ws.host.name() in plan.hosts, "unapproved destination")
    existing = ws.gh.find_pr(ws.repo, plan.branch)
    if existing:
        require(existing["author"] == ws.gh.login, "conflicting branch")
        return "PR #%d" % existing["number"]
    ref = "refs/heads/" + plan.branch
    old = gitutil.rev("refs/remotes/origin/" + plan.branch, cwd=ws.git_dir)
    require(not ws.gh.closed_branch(ws.repo, plan.branch), "release PR closed or rolled back. Owner decision required")
    if old:
        verify_branch(ws, base, old, plan)
        return open_pin(ws, plan, old, artifact(plan))
    updated = lock_after(ws.show(base, "kit.lock"), plan)
    data = artifact(plan)
    title = "Pin Kit to " + plan.tag
    with ws.worktree("release-pin", base) as folder:
        for path, content in (("kit.lock", updated.encode()), ("kit.pyz", data)):
            full = os.path.join(folder, path)
            require(os.path.isfile(full) and not os.path.islink(full), "expected a regular " + path)
            with open(full, "wb") as handle:
                handle.write(content)
        gitutil.run(["add", "--", "kit.lock", "kit.pyz"], cwd=folder)
        matching_files(ws, base, gitutil.out(["write-tree"], cwd=folder), plan)
        gitutil.run(["commit", "-q", "-m", title], cwd=folder)
        head = gitutil.rev("HEAD", cwd=folder)
        ws.push(head + ":" + ref)
    return open_pin(ws, plan, head, data)


def open_pin(ws, plan, head, download):
    title = "Pin Kit to " + plan.tag
    committed = gitutil.show_bytes(head, "kit.pyz", cwd=ws.git_dir)
    require(committed == download, "committed archive differs from the verified download")
    url = f"https://github.com/{plan.source}/releases/download/{plan.tag}/kit.pyz"
    digest = hashlib.sha256(download).hexdigest()
    evidence = (
        f"Kit verified the [download]({url}) against the approved SHA-256 and compared the committed file byte for byte. "
        "Reproduce these results from a checkout containing this PR commit.\n\n"
        "```console\n"
        f"$ curl -fsSL {url} | shasum -a 256\n{digest}  -\n"
        f"$ git show {head}:kit.pyz | shasum -a 256\n{digest}  -\n"
        f"$ git show {head}:kit.lock | grep '^checksum='\nchecksum={plan.checksum}\n"
        "```")
    policy = ws.show(ws.tip(), "PREFLIGHT.md")
    habits = preflight.habits_from(policy)
    if preflight.evidence_only(policy):
        habits = preflight.pr_habits(habits, {})
    reason = "exact release pin, no project feature change"
    body = prcmd.build_body(title, title, "session: kit:" + head, [], habits, "", kit_made=reason,
                            kit_marks={marks.THIN: ("applied", "kit: only kit.pyz and kit.lock change")},
                            description="Use %s for this project's checks. Only the Kit file and version record change." % plan.tag,
                            technical_details=evidence)
    number = prcmd.open_or_update(ws.gh, ws.repo, plan.branch, ws.target, title, body, habits)[0]
    return "PR #%d" % number


def current_approval(ws, settings, pr):
    plan = published(ws.gh, settings, ws.host, ws.repo)
    require(plan and plan.branch == pr["head_ref"], "no matching approved release")
    require(not ws.gh.closed_branch(ws.repo, plan.branch), "release already closed")
    require(not any(r["user"] == settings.role_login("owner") and r["state"] in ("CHANGES_REQUESTED", "DISMISSED")
                    for r in ws.gh.reviews(ws.repo, pr["number"])), "Owner review requires a decision")
    return plan


def is_pin_pr(ws, settings, pr):
    return bool(settings.option("release-source") and pr["author"] == ws.gh.login and pr["head_ref"].startswith(BRANCH))


def permits(ws, settings, pr, record, reviews):
    if not is_pin_pr(ws, settings, pr):
        return False
    require(ws.target == "main" and ws.pin_commit() == record["base"], "uncertified target")
    plan = current_approval(ws, settings, pr)
    require(all(proof.get("ok") for proof in record.get("proofs", [])), "failed release proof")
    head, base = pr["head_sha"], record["base"]
    verify_branch(ws, base, head, plan)
    matching_files(ws, base, record["tree"], plan, candidate=True)
    require(not record.get("review_skipped") and review.reviewers(settings) and
            {r.name for r in review.reviewers(settings)} <= {r["tool"] for r in review.current(reviews, head, base)
                                                            if r.get("finished") and r.get("verdict") == "approve"},
            "waiting for every configured reviewer to finish and approve")
    artifact(plan)
    return plan


def report(ws, plan, settings, summary):
    status = summary.get("release_pin")
    problem = isinstance(status, dict)
    if not status:
        return
    if status == "pinned":
        status = "Verified on main."
    elif not problem:
        number = int(status.split("#")[1])
        failed = any(r["pr"] == number and not r["ok"] for r in summary.get("checked", []))
        waiting = any(r["pr"] == number for r in summary.get("waiting", []))
        problem = failed or waiting or number in summary.get("failed_children", [])
        if not problem and number not in summary["merged"]:
            return
        status = "[PR #%d](https://github.com/%s/pull/%d)" % (number, ws.repo, number)
    else:
        status = "Check publication, reviewer readiness and the Runner log."
    issue = ws.gh.find_issue(plan.source, doors.ISSUE_TITLE, [settings.role_login("agent"), settings.role_login("owner")])
    marker = "<!-- kit:release-repo %s %s -->" % (plan.identity, ws.repo)
    result = "blocked" if problem else "merged"
    ws.gh.upsert_comment(plan.source, issue, marker, "%s\n%s for %s is %s. %s" %
                         (marker, plan.tag, ws.repo, result, status))
