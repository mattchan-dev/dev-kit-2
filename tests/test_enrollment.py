"""One enrollment reply, real Git and certificates, local GitHub, no privileged commands."""
import json
import os
import shutil
import sys
from pathlib import Path
from unittest import TestCase, mock

from harness import SETTINGS, SandboxTest, git
from proofs.release_door import DOOR
from test_publish_release import publish_release
from kit import audit, doors, enrollment, errors, github, host, hosts, releasehost, rollout, runner, settings
from verify import REPO, GATEKEEPER

ROLES = "role owner github=owner\nrole agent github=agent\nrole gatekeeper app=kit-gatekeeper\n"
GROUP = "option release-source org/app\noption release-repos org/app\noption release-hosts wsl-a,wsl-b\n"
NEW = "org/new"
CURRENT = [REPO, "org/b", "org/c", "org/d", "org/e"]
FIVE = GROUP.replace("release-repos org/app", "release-repos " + ",".join(CURRENT))


class ScopeTest(TestCase):
    def test_only_one_project_in_the_same_organization_and_an_existing_primary(self):
        policy = settings.load_text(ROLES + FIVE)
        request = enrollment.Request(NEW, "a"*40, "wsl-a")
        self.assertEqual(request.validate(policy), request)
        for change in (dict(repo="other/new"), dict(repo="org/app\nrepo org/no"), dict(primary="new"), dict(commit="main")):
            with self.assertRaises(errors.KitError):
                request._replace(**change).validate(policy)

    def test_audit_requires_its_own_exact_line(self):
        command = "kit acknowledge release-audit " + "1"*64
        answer = "kit enroll yes " + "f"*64
        self.assertTrue(audit.acknowledgment_matches(answer + "\n" + command, command))
        for bad in (answer, answer + " " + command, "someone said\n" + command, command + "0"):
            self.assertFalse(audit.acknowledgment_matches(bad, command))


class EnrollmentTest(SandboxTest):
    def setUp(self):
        self.extra_settings = FIVE + DOOR + 'reviewer codex run="false" version="echo 1.0" trusted=no\n'
        super().setUp()
        sb = self.sb
        sb.add_host("wsl-b")
        for patch in (mock.patch.dict(os.environ, sb.env(GATEKEEPER), clear=True),
                      mock.patch.object(releasehost, "POLICY", str(Path(sb.dir, "policy"))),
                      mock.patch.object(releasehost, "LAUNCHER", sb.kit),
                      mock.patch.object(releasehost, "RECEIPT", str(Path(sb.dir, "receipt")))):
            patch.start()
            self.addCleanup(patch.stop)
        self.gh, self.agent, self.owner = [sb.fake(name) for name in (GATEKEEPER, "agent", "owner")]
        self.issue = self.agent.open_issue(REPO, doors.ISSUE_TITLE, "Approvals")
        Path(releasehost.RECEIPT).write_text("installed")
        Path(releasehost.POLICY).write_text(ROLES + FIVE + "option enrollment-issue %d\n" % self.issue)
        for path in sb.hosts.values():
            with open(path, "a") as handle:
                handle.writelines("repo %s target=main\n" % name for name in CURRENT[1:])
        self.machine = host.load()
        self.policy = settings.load(releasehost.POLICY)
        state = json.loads(Path(sb.state).read_text())
        for name in CURRENT[1:]:
            folder = str(Path(sb.dir, "github", name + ".git"))
            shutil.copytree(sb.base, folder)
            state["repos"][name] = dict(state["repos"][REPO], path=folder)
        new = Path(sb.dir, "new")
        git(["init", "-q", "-b", "main", str(new)], sb.dir)
        for filename in ("kit.lock", "kit.pyz"):
            shutil.copyfile(Path(sb.owner, filename), new / filename)
        (new / "kit-settings").write_text(SETTINGS.replace(REPO, NEW) + "option release-source org/app\n"
                                          + 'reviewer codex run="false" version="echo 1.0" trusted=no\n')
        git(["add", "kit-settings", "kit.lock", "kit.pyz"], new)
        git(["commit", "-qm", "Install the same Kit with only its own release source"], new)
        folder = str(Path(sb.dir, "github", NEW + ".git"))
        git(["clone", "-q", "--bare", str(new), folder], sb.dir)
        state["repos"][NEW] = dict(state["repos"][REPO], path=folder)
        Path(sb.state).write_text(json.dumps(state))

    def comments(self):
        return self.gh.list_comments(REPO, self.issue)

    def public(self, source, endpoint):
        self.assertEqual(source, REPO)
        if endpoint == "/releases/latest":
            return {"tag_name": self.sb.version}
        self.assertEqual(endpoint, "/issues/%d/comments?per_page=100&page=1" % self.issue)
        return [dict(id=c["id"], issue_url="https://api.github.com/repos/%s/issues/%s" % (source, self.issue),
                     user=dict(login=c["author"]), body=c["body"], created_at=1, updated_at=1 + c["edited"])
                for c in self.gh.list_comments(source, self.issue)]

    def propose(self):
        args = ["setup", "enroll", "--repo", NEW, "--primary", "wsl-a"]
        result = self.sb.kit_run(args, self.sb.agent, "agent", KIT_REPO=REPO)
        self.assertIn("issues/%d" % self.issue, result.stdout)
        return "$ kit " + " ".join(args) + "\n" + result.stdout

    def prepare(self):
        self.assertIsNone(enrollment.probe(self.machine, self.gh, self.policy))
        question = self.comments()[-1]["body"]
        self.assertIn("### Register " + NEW, question)
        return question.split("```")[1].strip()

    def test_edited_reply_wrong_author_and_changed_main_fail_closed(self):
        self.propose()
        answer = self.prepare()
        self.agent.add_comment(REPO, self.issue, answer)
        self.assertIsNone(enrollment.probe(self.machine, self.gh, self.policy))
        reply = self.owner.add_comment(REPO, self.issue, answer)
        self.owner.edit_own_comment(REPO, reply, answer)
        self.assertIsNone(enrollment.probe(self.machine, self.gh, self.policy))
        self.owner.add_comment(REPO, self.issue, answer)
        with mock.patch.object(runner.Workspace, "tip", return_value="a"*40), \
                mock.patch.object(runner.Workspace, "pin_commit", return_value=self.sb.main_tip()):
            with self.assertRaisesRegex(errors.KitError, "main moved"):
                enrollment.probe(self.machine, self.gh, self.policy)

    def test_permission_change_invalidates_reply(self):
        self.propose()
        identities = self.gh.write_identities
        app = dict(kind="app", name="helper", permission=audit.appaccess.DIRECT, scope="yes")
        with mock.patch.object(self.gh, "write_identities", side_effect=lambda r: identities(r) + ([app] if r == NEW else [])):
            answer = self.prepare()
            self.assertIn("kit acknowledge release-audit", answer)
            for text in (answer.splitlines()[0], answer[:-1] + ("0" if answer[-1] != "0" else "1")):
                self.owner.add_comment(REPO, self.issue, text)
                self.assertIs(enrollment.confirmed(self.policy, self.comments()), self.policy)
                self.assertIsNone(enrollment.probe(self.machine, self.gh, self.policy))
            self.owner.add_comment(REPO, self.issue, answer)
            with mock.patch.object(releasehost, "reconcile_jobs"):
                self.assertTrue(enrollment.probe(self.machine, self.gh, self.policy)["enrollment"])
            app["name"] = "different"
            self.assertIsNone(enrollment.probe(self.machine, self.gh, self.policy))
            self.assertNotEqual(answer, self.prepare())
            self.assertFalse(enrollment.history(self.policy, self.comments()).pending)
            with mock.patch.object(rollout, "remote_ref", return_value="f"*40):
                enrollment.propose(self.policy, self.agent, NEW, "wsl-a")
            self.assertIn("f"*40, self.comments()[-1]["body"])
            app["kind"] = "user"
            with self.assertRaisesRegex(errors.KitError, "permission audit"):
                enrollment.probe(self.machine, self.gh, self.policy)

    def test_unknown_signer_or_tampered_exchange_cannot_register(self):
        self.propose()
        with mock.patch.object(enrollment.lockfile, "host_keys", side_effect=[{"wsl-a": "known"}, {"wsl-a": "other"}]):
            with self.assertRaisesRegex(errors.KitError, "signing keys"):
                enrollment.probe(self.machine, self.gh, self.policy)
        answer = self.prepare()
        self.owner.add_comment(REPO, self.issue, answer)
        for index in range(3):
            comments = self.comments()
            comments[index]["tampered"] = True
            with mock.patch.object(self.gh, "list_comments", return_value=comments):
                self.assertIsNone(enrollment.probe(self.machine, self.gh, self.policy))

    def test_explicit_consent_checked_before_question_and_again_before_registration(self):
        self.propose()
        for option in ("release-hosts wsl-b", "release-repos org/different"):
            policy = settings.load_text(ROLES + "option release-source org/app\noption " + option + "\n")
            with mock.patch.object(runner.Workspace, "settings_at", return_value=policy):
                with self.assertRaisesRegex(errors.KitError, "consent"):
                    enrollment.probe(self.machine, self.gh, self.policy)
            self.assertEqual(len(self.comments()), 1)
        self.owner.add_comment(REPO, self.issue, self.prepare())
        with mock.patch.object(runner.Workspace, "settings_at", return_value=policy):
            with self.assertRaisesRegex(errors.KitError, "consent"):
                enrollment.probe(self.machine, self.gh, self.policy)

    def test_public_edit_timestamps_at_both_boundaries(self):
        self.propose()
        self.owner.add_comment(REPO, self.issue, self.prepare())
        with mock.patch.object(releasehost, "reconcile_jobs"):
            record = enrollment.probe(self.machine, self.gh, self.policy)
        public = github.RealGitHub(None, GATEKEEPER)
        for index in range(3):
            page = self.public(REPO, "/issues/%d/comments?per_page=100&page=1" % self.issue)
            for item in page:
                item.update(created_at="2026-01-01T12:00:00Z", updated_at="2026-01-01T12:00:00Z")
            page[index]["updated_at"] = "2026-01-01T12:00:01Z"
            with mock.patch.object(public, "_pages", return_value=page):
                comments = public.list_comments(REPO, self.issue)
            with mock.patch.object(self.gh, "list_comments", return_value=comments):
                self.assertIsNone(enrollment.probe(self.machine, self.gh, self.policy))
            with mock.patch.object(releasehost, "public", return_value=page), self.assertRaises(errors.KitError):
                releasehost.confirm_membership(self.policy, self.machine, record)

    def test_overlapping_requests_and_replayed_approval(self):
        self.propose()
        first_answer = self.prepare()
        with mock.patch.object(rollout, "remote_ref", return_value="f"*40), self.assertRaisesRegex(errors.KitError, "outstanding"):
            enrollment.propose(self.policy, self.agent, "org/another", "wsl-b")
        first = self.comments()
        second = enrollment.Request("org/another", "f"*40, "wsl-b")
        self.agent.add_comment(REPO, self.issue, second.body())
        self.owner.add_comment(REPO, self.issue, first_answer)
        self.assertIs(enrollment.confirmed(self.policy, self.comments()), self.policy)
        self.assertEqual(enrollment.latest(self.policy, self.comments())["body"], second.body())
        self.assertEqual(enrollment.replies(enrollment.decision_for(self.policy, self.machine, self.comments()[2], "", ""),
                                            self.policy, self.comments()), (None, None))
        history = list(first)
        names = list(CURRENT)
        for addition in (NEW, second.repo):
            if addition != NEW:
                intent = dict(self.comments()[2], id=len(history) + 1)
                history.append(intent)
                decision = enrollment.Decision(REPO, self.issue, intent["id"], second, names, ["wsl-a", "wsl-b"],
                                               "release-1", "sha256:" + "a"*64, "", "")
                history.append(dict(first[1], id=len(history) + 1, body=decision.question()))
            reply = first_answer if addition == NEW else decision.answer()
            history.append(dict(self.comments()[3], id=len(history) + 1, body=reply))
            start = enrollment.start_text(history[-3]["id"], history[-2]["id"], history[-1]["id"])
            history.append(dict(first[1], id=len(history) + 1, body=start))
            names.append(addition)
            for computer in ("wsl-a", "wsl-b"):
                with self.assertRaisesRegex(errors.KitError, computer):
                    enrollment.confirmed(self.policy, history)
                marker = enrollment.RECEIPT + "%s %s %s -->" % (reply.split()[-1], computer, ",".join(sorted(names)))
                history.append(dict(first[1], id=len(history) + 1, body=marker))
            history.append(dict(self.comments()[3], id=len(history) + 1, body=first_answer))
            self.assertEqual(enrollment.confirmed(self.policy, history).option("release-repos"), ",".join(sorted(names)))

    def test_editing_a_replacement_never_revives_the_superseded_question(self):
        self.propose()
        answer = self.prepare()
        question = self.comments()[-1]["id"]
        replacement = enrollment.Request(NEW, "f"*40, "wsl-a").body()
        later = self.agent.add_comment(REPO, self.issue, replacement)
        reply = self.owner.add_comment(REPO, self.issue, answer)
        record = dict(enrollment=answer.split()[-1], question=question, approval=reply, warning="", acknowledgment="")
        for body in (replacement + " edited", "marker removed"):
            self.agent.edit_own_comment(REPO, later, body)
            self.assertIsNone(enrollment.probe(self.machine, self.gh, self.policy))
            self.assertIsNone(enrollment.history(self.policy, self.comments()).approval)
            with mock.patch.object(releasehost, "public", side_effect=self.public), self.assertRaises(errors.KitError):
                releasehost.confirm_membership(self.policy, self.machine, record)

    def test_surviving_question_prevents_deleted_request_from_reviving_an_older_approval(self):
        self.propose()
        answer = self.prepare()
        question = self.comments()[-1]["id"]
        replacement = enrollment.Request(NEW, "f"*40, "wsl-a")
        later = self.agent.add_comment(REPO, self.issue, replacement.body())
        decision = enrollment.decision_for(self.policy, self.machine, self.comments()[-1], "", "")
        self.gh.add_comment(REPO, self.issue, decision.question())
        reply = self.owner.add_comment(REPO, self.issue, answer)
        record = dict(enrollment=answer.split()[-1], question=question, approval=reply, warning="", acknowledgment="")
        remaining = [c for c in self.comments() if c["id"] != later]
        delayed = remaining[:2] + [remaining[-1], dict(remaining[-2], id=reply + 1)]
        for messages in (remaining, delayed):
            with self.subTest(order=[c["id"] for c in messages]), mock.patch.object(self.gh, "list_comments", return_value=messages):
                self.assertIsNone(enrollment.probe(self.machine, self.gh, self.policy))
                self.assertIsNone(enrollment.history(self.policy, messages).approval)
                with mock.patch.object(releasehost, "public", side_effect=self.public), self.assertRaises(errors.KitError):
                    releasehost.confirm_membership(self.policy, self.machine, record)
        after_approval = replacement._replace(primary="wsl-b")
        retry = dict(self.comments()[2], id=reply + 1, body=after_approval.body())
        later_question = enrollment.decision_for(self.policy, self.machine, retry, "", "").question()
        still_approved = remaining[:2] + [remaining[-1], dict(remaining[-2], id=reply + 2, body=later_question)]
        self.assertEqual(enrollment.history(self.policy, still_approved).approval["id"], reply)

    def test_delayed_question_cannot_split_the_hosts_after_a_verified_start(self):
        self.propose()
        answer = self.prepare()
        replacement = enrollment.Request(NEW, "f"*40, "wsl-b")
        later = self.agent.add_comment(REPO, self.issue, replacement.body())
        delayed = enrollment.decision_for(self.policy, self.machine, self.comments()[-1], "", "")
        self.owner.add_comment(REPO, self.issue, answer)
        read = self.gh.list_comments

        def after_deletion(repo, issue):
            return [c for c in read(repo, issue) if c["id"] != later]

        with mock.patch.object(self.gh, "list_comments", side_effect=after_deletion):
            self.finish_registration(answer, lambda: self.gh.add_comment(REPO, self.issue, delayed.question()))

    def test_unrelated_agent_edits_after_install_preserve_only_the_recorded_approval(self):
        self.propose()
        earlier = self.agent.add_comment(REPO, self.issue, "Preparing the project")
        answer = self.prepare()
        later = self.agent.add_comment(REPO, self.issue, "Waiting for the Owner")
        self.owner.add_comment(REPO, self.issue, answer)

        def edit_notes():
            self.agent.edit_own_comment(REPO, earlier, "Preparation finished")
            self.agent.edit_own_comment(REPO, later, "Approved")
            messages = self.comments()
            start = messages[-1]
            wrong_reply = enrollment.start_text(messages[0]["id"], messages[2]["id"], earlier)
            for invalid in (dict(start, author="agent"), dict(start, edited=True), dict(start, body=wrong_reply)):
                self.assertIsNone(enrollment.history(self.policy, messages[:-1] + [invalid]).approval)

        self.finish_registration(answer, edit_notes)

    def finish_registration(self, answer, after_primary_write):
        with mock.patch.object(releasehost, "public", side_effect=self.public), mock.patch.object(releasehost, "reconcile_jobs"):
            for name in self.sb.hosts:
                with mock.patch.dict(os.environ, self.sb.env(GATEKEEPER, name), clear=True):
                    machine = host.load()
                    record = releasehost.probe(machine, self.gh, self.policy)
                    self.assertEqual(record["enrollment"], answer.split()[-1])
                    if name == "wsl-a":
                        page = self.public(REPO, "/issues/%d/comments?per_page=100&page=1" % self.issue)
                        with mock.patch.object(releasehost, "public", return_value=page[:-1]), self.assertRaises(errors.KitError):
                            releasehost.confirm_membership(self.policy, machine, record)
                    with mock.patch.object(releasehost, "enrolled_probe", return_value=record):
                        releasehost.install_membership(self.policy, machine, record, None)
                    if name == "wsl-a":
                        after_primary_write()
                    active = host.load()
                    self.assertEqual(active.repos()[-1].opts["enrolled"], record["enrollment"])
                    workspace = runner.Workspace(NEW, self.gh, active)
                    hosts.register(workspace.git_dir, name, sys.platform, self.gh.git_env())
                    enrollment.probe(active, self.gh, enrollment.local_policy(active, self.policy))
            self.assertEqual(sum("kit:enroll-start" in c["body"] for c in self.comments()), 1)
            self.assertEqual(enrollment.confirmed(self.policy, self.comments()).option("release-repos"), ",".join(CURRENT + [NEW]))

    def test_approval_and_first_write_during_a_stale_proposal(self):
        self.propose()
        answer = self.prepare()
        identity = answer.split()[-1]

        def install(name):
            with mock.patch.dict(os.environ, self.sb.env(GATEKEEPER, name), clear=True), \
                    mock.patch.object(releasehost, "public", side_effect=self.public), \
                    mock.patch.object(releasehost, "reconcile_jobs"):
                machine = host.load()
                record = releasehost.probe(machine, self.gh, self.policy)
                self.assertEqual(record["enrollment"], identity)
                with mock.patch.object(releasehost, "enrolled_probe", return_value=record):
                    releasehost.install_membership(self.policy, machine, record, None)
                self.assertEqual(host.load().repos()[-1].opts["enrolled"], identity)

        def concurrent_approval(*args):
            self.owner.add_comment(REPO, self.issue, answer)
            install("wsl-a")
            return "f"*40

        with mock.patch.object(rollout, "remote_ref", side_effect=concurrent_approval):
            enrollment.propose(self.policy, self.agent, NEW, "wsl-a")
        self.assertIn("f"*40, self.comments()[-1]["body"])
        self.gh.add_comment(REPO, self.issue, self.comments()[1]["body"])
        self.assertEqual(enrollment.latest(self.policy, self.comments()), self.comments()[0])
        for name in self.sb.hosts:
            if name == "wsl-b":
                install(name)
            with mock.patch.dict(os.environ, self.sb.env(GATEKEEPER, name), clear=True):
                machine = host.load()
                ws = runner.Workspace(NEW, self.gh, machine)
                hosts.register(ws.git_dir, name, sys.platform, self.gh.git_env())
                enrollment.probe(machine, self.gh, enrollment.local_policy(machine, self.policy))
        self.assertEqual(enrollment.confirmed(self.policy, self.comments()).option("release-repos"), ",".join(CURRENT + [NEW]))
        self.assertEqual(enrollment.latest(self.policy, self.comments()), self.comments()[0])

    def test_sixth_project(self):
        before = {name: git(["show-ref"], self.gh.clone_url(name)) for name in CURRENT}
        previous = rollout.Release.from_settings(self.policy, "b"*40, "release-1", "sha256:" + "a"*64)
        old = self.agent.add_comment(REPO, self.issue, previous.request())
        used = self.owner.add_comment(REPO, self.issue, "kit door yes " + previous.identity)
        self.gh.add_comment(REPO, self.issue, doors.tag_result_text(dict(request=old, used=used, ok=True,
                                                                        tag=previous.tag, commit=previous.commit)))
        journey = self.propose()
        self.propose()
        self.assertEqual(len(self.comments()), 4)
        answer = self.prepare()
        self.owner.add_comment(REPO, self.issue, answer)
        prior = runner.Workspace(NEW, self.gh, self.machine)
        hosts.register(prior.git_dir, "wsl-a", sys.platform, self.gh.git_env())
        with mock.patch.dict(os.environ, self.sb.env(GATEKEEPER, "wsl-b"), clear=True):
            self.assertEqual(enrollment.probe(host.load(), self.gh, self.policy), {})
        for position, (name, path) in enumerate(self.sb.hosts.items(), 1):
            with mock.patch.dict(os.environ, self.sb.env(GATEKEEPER, name), clear=True), \
                    mock.patch.object(releasehost, "public", side_effect=self.public), \
                    mock.patch.object(releasehost, "reconcile_jobs") as jobs:
                machine = host.load()
                record = releasehost.probe(machine, self.gh, self.policy)
                jobs.assert_called_with(repair=False)
                original = Path(path).read_bytes()
                with self.assertRaises(errors.KitError):
                    releasehost.confirm_membership(self.policy, machine, dict(record, enrollment="0"*64))
                with self.assertRaisesRegex(errors.KitError, "administrator"):
                    releasehost.confirm_membership(settings.load_text(ROLES + FIVE), machine, record)
                original_page = self.public(REPO, "/issues/%d/comments?per_page=100&page=1" % self.issue)
                later = dict(original_page[3], id=original_page[4]["id"] + 1)
                page = original_page[:5] + [original_page[0]] * 95
                with mock.patch.object(releasehost, "public", side_effect=[page, [later] + original_page[5:]]):
                    with self.assertRaisesRegex(errors.KitError, "approval changed"):
                        releasehost.confirm_membership(self.policy, machine, record)
                page = original_page + [original_page[0]] * (100 - len(original_page))
                late_retry = dict(later, id=original_page[-1]["id"] + 1)
                with mock.patch.object(releasehost, "public", side_effect=[page, [late_retry], {"tag_name": self.sb.version}]):
                    self.assertEqual(releasehost.confirm_membership(self.policy, machine, record).identity, record["enrollment"])
                with mock.patch.object(releasehost, "enrolled_probe", return_value={}):
                    with self.assertRaises(errors.KitError):
                        releasehost.install_membership(self.policy, machine, record, None)
                self.assertEqual(Path(path).read_bytes(), original)
                with mock.patch.object(releasehost, "enrolled_probe", return_value=record):
                    releasehost.install_membership(self.policy, machine, record, None)
                machine = host.load()
                self.assertEqual([r.name for r in machine.repos()], CURRENT + [NEW])
                current = enrollment.local_policy(machine, self.policy)
                if position == 1:
                    after_write = self.comments()
                    with mock.patch.object(rollout, "remote_ref", return_value="f"*40):
                        with self.assertRaisesRegex(errors.KitError, "waiting for matching enrollment reports"):
                            enrollment.propose(self.policy, self.agent, NEW, "wsl-a")
                    self.assertEqual(self.comments(), after_write)
                    with mock.patch.dict(os.environ, self.sb.env(GATEKEEPER, "wsl-b"), clear=True):
                        self.assertEqual(enrollment.probe(host.load(), self.gh, self.policy), {})
                ws = runner.Workspace(NEW, self.gh, machine)
                ws.fetch()
                registry = hosts.register(ws.git_dir, name, sys.platform, self.gh.git_env())
                self.assertEqual(registry["active"], "wsl-a")
                for _ in range(2):
                    self.assertIsNone(enrollment.probe(machine, self.gh, current))
                self.assertEqual(sum(c["body"].startswith(enrollment.RECEIPT) for c in self.comments()), position)
                journey += self.comments()[-1]["body"].splitlines()[-1] + "\n"
                if position == 1:
                    with self.assertRaisesRegex(errors.KitError, "wsl-b") as pending:
                        enrollment.confirmed(self.policy, self.comments())
                    journey += str(pending.exception) + "\n"
        scope = enrollment.check_scope(machine, self.policy, self.comments())
        minimal = ws.settings_at(ws.tip())
        self.assertFalse(minimal.option("release-repos"))
        self.assertEqual(enrollment.local_policy(machine, minimal, NEW).option("release-repos"), ",".join(CURRENT + [NEW]))
        for changed in (FIVE.replace("wsl-a,wsl-b", "wsl-a"), "option release-source org/app\noption release-hosts wsl-a,wsl-b\n"):
            with self.assertRaisesRegex(errors.KitError, "consent"):
                enrollment.local_policy(machine, settings.load_text(ROLES + changed), CURRENT[1])
        mismatched = self.comments()
        mismatched[-1]["body"] = mismatched[-1]["body"].replace("," + NEW, "")
        with self.assertRaisesRegex(errors.KitError, "disagree"):
            enrollment.confirmed(self.policy, mismatched)
        self.assertEqual(list(rollout.authorized(scope, self.comments())), [])
        with mock.patch.object(rollout.prcmd, "detect_repo", return_value=REPO):
            source = settings.load(str(Path(self.sb.agent, "kit-settings")))
            rollout.request(self.sb.agent, source, self.agent, "release-2", "c"*40, "sha256:" + "d"*64)
        expected = previous._replace(repos=tuple(CURRENT + [NEW]), tag="release-2", commit="c"*40, checksum="sha256:" + "d"*64)
        self.assertEqual(self.comments()[-1]["body"], expected.request())
        self.assertEqual(list(rollout.authorized(scope, self.comments())), [])
        self.owner.add_comment(REPO, self.issue, "kit door yes " + expected.identity)
        plan, request, approval = next(rollout.authorized(scope, self.comments()))
        self.assertEqual(plan, expected)
        self.gh.add_comment(REPO, self.issue, doors.tag_result_text(dict(request=request, used=approval, ok=True,
                                                                        tag=plan.tag, commit=plan.commit)))
        for release in (previous, plan):
            self.assertEqual(publish_release.door_record(self.gh, REPO, source, release.tag, release.commit), release.checksum)
        with mock.patch.object(self.gh, "list_tags", return_value=[plan.tag]), \
                mock.patch.object(rollout, "remote_ref", return_value=plan.commit):
            self.assertEqual(rollout.published(self.gh, minimal, machine, NEW), plan)
        self.assertEqual(before, {name: git(["show-ref"], self.gh.clone_url(name)) for name in CURRENT})
        self.assertFalse(any(self.gh.list_open_prs(name) for name in CURRENT + [NEW]))
        if getattr(self, "journey_path", None):
            self.journey_path.write_text("CLI\n" + journey + "Verified unchanged Git refs in all five original projects. "
                                         "No enrollment PRs. The next release request lists six projects.\n")
