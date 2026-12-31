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
from kit import audit, doors, enrollment, errors, host, hosts, releasehost, rollout, runner, settings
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
            self.owner.add_comment(REPO, self.issue, answer)
            with mock.patch.object(releasehost, "reconcile_jobs"):
                self.assertTrue(enrollment.probe(self.machine, self.gh, self.policy)["enrollment"])
            app["name"] = "different"
            self.assertIsNone(enrollment.probe(self.machine, self.gh, self.policy))
            self.assertNotEqual(answer, self.prepare())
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
                later = dict(original_page[3], id=original_page[-1]["id"] + 1)
                page = original_page + [original_page[0]] * (100 - len(original_page))
                with mock.patch.object(releasehost, "public", side_effect=[page, [later]]):
                    with self.assertRaisesRegex(errors.KitError, "approval changed"):
                        releasehost.confirm_membership(self.policy, machine, record)
                with mock.patch.object(releasehost, "enrolled_probe", return_value={}):
                    with self.assertRaises(errors.KitError):
                        releasehost.install_membership(self.policy, machine, record, None)
                self.assertEqual(Path(path).read_bytes(), original)
                with mock.patch.object(releasehost, "enrolled_probe", return_value=record):
                    releasehost.install_membership(self.policy, machine, record, None)
                machine = host.load()
                self.assertEqual([r.name for r in machine.repos()], CURRENT + [NEW])
                current = enrollment.local_policy(machine, self.policy)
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
        self.assertEqual(enrollment.local_policy(machine, minimal).option("release-repos"), ",".join(CURRENT + [NEW]))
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
