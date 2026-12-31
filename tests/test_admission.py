"""One enrollment reply, real Git and certificates, local GitHub, no privileged commands."""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import TestCase, mock

from harness import SandboxTest, git
from test_doors_review import FAKE_REVIEWER
from kit import admission, audit, doors, errors, host, hosts, releasehost, rollout, runner, settings
from verify import REPO, GATEKEEPER

ROLES = "role owner github=owner\nrole agent github=agent\nrole gatekeeper app=kit-gatekeeper\n"
GROUP = "option release-source org/app\noption release-repos org/app\noption release-hosts wsl-a,wsl-b\n"
NEW = "org/new"
CURRENT = [REPO, "org/b", "org/c", "org/d", "org/e"]
FIVE = GROUP.replace("release-repos org/app", "release-repos " + ",".join(CURRENT))


class ScopeTest(TestCase):
    def test_only_an_addition_in_the_same_group(self):
        policy = settings.load_text(ROLES + GROUP)
        plan = admission.Plan(REPO, NEW, "wsl-a", ["wsl-a", "wsl-b"], {REPO: "a"*40, NEW: "b"*40},
                              "release-1", "sha256:" + "c"*64)
        plan.validate(policy)
        for change in (dict(primary="other"), dict(hosts=["wsl-a"]), dict(source=NEW), dict(bases={NEW: "a"*40}),
                       dict(repo="org/bad\nrepo other/app"), dict(bases={REPO: "a"*40, "other/new": "b"*40}, repo="other/new")):
            with self.assertRaises(errors.KitError):
                plan._replace(**change).validate(policy)

    def test_audit_requires_its_own_exact_line(self):
        command = "kit acknowledge release-audit " + "1"*64
        answer = "kit enroll yes " + "f"*64
        self.assertTrue(audit.acknowledgment_matches(answer + "\n" + command, command))
        for bad in (answer, answer + " " + command, "someone said\n" + command, command + "0"):
            self.assertFalse(audit.acknowledgment_matches(bad, command))


class EnrollmentTest(SandboxTest):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        tool = Path(folder.name, "review")
        tool.write_text(FAKE_REVIEWER)
        self.extra_settings = FIVE + 'reviewer codex run="sh %s" version="echo 1.0" trusted=no\n' % tool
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
        self.policy = releasehost.local_policy(self.machine)
        state = json.loads(Path(sb.state).read_text())
        for name in CURRENT[1:] + [NEW]:
            folder = str(Path(sb.dir, "github", name + ".git"))
            shutil.copytree(sb.base, folder)
            state["repos"][name] = dict(state["repos"][REPO], path=folder)
        Path(sb.state).write_text(json.dumps(state))
        self.plan = admission.Plan(REPO, NEW, "wsl-a", ["wsl-a", "wsl-b"], dict.fromkeys(CURRENT + [NEW], sb.main_tip()),
                                   sb.version, releasehost.launcher.own_checksum(sb.kit))
        self.ws = runner.Workspace(REPO, self.gh, self.machine)
        self.ws.fetch()
        hosts.register(self.ws.git_dir, "wsl-a", sys.platform, self.gh.git_env())

    def public(self, source, endpoint):
        self.assertEqual(source, REPO)
        if endpoint == "/releases/latest":
            return {"tag_name": self.plan.tag}
        key = int(endpoint.split("/")[-1])
        comment = next(c for c in self.gh.list_comments(source, self.issue) if c["id"] == key)
        return dict(issue_url="https://api.github.com/repos/%s/issues/%s" % (source, self.issue),
                    user=dict(login=comment["author"]), body=comment["body"], created_at=1, updated_at=1 + comment["edited"])

    def decision(self):
        return admission.latest(self.policy, self.machine, self.gh)

    def test_wrong_author_edited_reply_and_superseded_plan(self):
        admission.propose(self.plan, self.policy, self.agent)
        admission.propose(self.plan, self.policy, self.agent)
        self.assertEqual(len(self.gh.list_comments(REPO, self.issue)), 1)
        plan, _, _ = self.decision()
        self.owner.add_comment(REPO, self.issue, plan.answer())
        self.gh.add_comment(REPO, self.issue, plan.question())
        self.agent.add_comment(REPO, self.issue, plan.answer())
        self.assertIsNone(self.decision()[2])
        answer = self.owner.add_comment(REPO, self.issue, plan.answer())
        self.assertEqual(self.decision()[2], answer)
        self.owner.edit_own_comment(REPO, answer, plan.answer())
        self.assertIsNone(self.decision()[2])
        self.owner.add_comment(REPO, self.issue, plan.answer())
        admission.propose(self.plan._replace(primary="wsl-b"), self.policy, self.agent)
        self.assertIsNone(self.decision()[2])
        self.assertFalse(self.gh.list_open_prs(NEW))

    def test_access_warning_needs_the_same_reply_and_same_permissions(self):
        identities = self.gh.write_identities
        app = dict(kind="app", name="helper", permission=audit.appaccess.DIRECT, scope="yes")
        with mock.patch.object(self.gh, "write_identities", side_effect=lambda r: identities(r) + ([app] if r == NEW else [])):
            admission.propose(self.plan, self.policy, self.agent)
            decision, _, _ = self.decision()
            self.assertIn("helper", decision.question())
            self.gh.add_comment(REPO, self.issue, decision.question())
            self.owner.add_comment(REPO, self.issue, decision.answer().splitlines()[0])
            self.assertIsNone(self.decision()[2])
            approved = self.owner.add_comment(REPO, self.issue, decision.answer())
            self.assertEqual(self.decision()[2], approved)
            policy = settings.load_text(ROLES + FIVE.replace("org/e", "org/e," + NEW))
            future = rollout.Release.from_settings(policy, "a"*40, "release-2", "sha256:" + "c"*64)
            self.assertEqual(audit.verify_release(future, policy, self.machine, self.gh)["acknowledgment"], approved)
            app["name"] = "changed"
            self.assertIsNone(self.decision()[2])
            with self.assertRaises(errors.KitError):
                audit.verify_release(future, policy, self.machine, self.gh)
            app["kind"] = "user"
            with self.assertRaisesRegex(errors.KitError, "permission audit"):
                self.decision()

    def test_install_a_new_release_before_considering_enrollment(self):
        future = rollout.Release.from_settings(self.policy, "a"*40, "release-2", "sha256:" + "c"*64)
        with mock.patch.object(rollout, "published", return_value=future), mock.patch.object(releasehost, "enrollment_probe") as enroll:
            with self.assertRaisesRegex(errors.KitError, "release approval missing"):
                releasehost.probe(self.machine, self.gh, self.policy)
            enroll.assert_not_called()

    def test_approval_checks_policies_and_registers_both_hosts(self):
        clones = Path(self.sb.dir, "clones")
        clones.mkdir()
        for name in CURRENT + [NEW]:
            directory = clones / name.split("/")[1]
            origin = Path(self.gh.clone_url(name))
            git(["clone", "-q", "-o", "upstream", str(origin), str(directory)], clones)
            url = "git@github.com:%s.git" % name
            git(["remote", "set-url", "upstream", url], directory)
        args = ["setup", "enroll", "--dir", str(clones), "--repo", NEW, "--primary", "wsl-a"]
        for flags in ([], ["--request"], ["--request"]):
            self.sb.kit_run(args + flags, str(clones / "app"), "agent", GIT_ALLOW_PROTOCOL="ssh",
                            GIT_SSH_VARIANT="ssh", GIT_SSH_COMMAND="sh -c 'exec git upload-pack .'")
            self.assertEqual(len(self.gh.list_comments(REPO, self.issue)), int(bool(flags)))
        self.assertIn("Owner", admission.poll(self.ws))
        decision, question, approval = self.decision()
        self.assertIsNotNone(question)
        self.assertIsNone(approval)
        self.assertFalse(self.gh.list_open_prs(NEW))
        self.owner.add_comment(REPO, self.issue, decision.answer())
        with mock.patch.object(runner, "advisory_readiness", return_value=[dict(ok=False)]):
            with self.assertRaisesRegex(errors.KitError, "reviewer not ready"):
                admission.poll(self.ws)
        self.assertFalse(any(self.gh.list_open_prs(r) for r in CURRENT + [NEW]))
        status = admission.poll(self.ws)
        self.assertEqual(releasehost.enrollment_probe(self.machine, self.gh, self.policy), {})
        self.assertFalse(self.gh.list_open_prs(NEW), status)
        pr = self.gh.find_pr(REPO, decision.branch)
        self.ws.fetch()
        with self.ws.worktree("negative", pr["head_sha"]) as folder:
            Path(folder, "extra").write_text("unrelated")
            git(["add", "extra"], folder)
            with self.assertRaisesRegex(errors.KitError, "unexpected enrollment"):
                admission.exact(self.ws, self.plan, git(["write-tree"], folder),
                                admission.expected(self.ws, self.plan, self.policy), candidate=True)
        with mock.patch.object(runner, "advisory_readiness", return_value=[dict(ok=False)]):
            failed = runner.check_pr(self.ws, self.machine, pr["number"], True)
        self.assertFalse(failed["merged"])
        self.assertIn("readiness", str(failed.get("waiting")), failed)
        admission.poll(self.ws)
        self.assertEqual(len(self.gh.list_open_prs(REPO)), 1)
        result = runner.check_pr(self.ws, self.machine, pr["number"], True)
        self.assertEqual(result["merged"], [pr["number"]], result)
        for name in CURRENT[1:]:
            target = runner.Workspace(name, self.gh, self.machine)
            target.fetch()
            hosts.register(target.git_dir, "wsl-a", sys.platform, self.gh.git_env())
            number = self.gh.find_pr(name, decision.branch)["number"]
            checked = runner.check_pr(target, self.machine, number, True)
            self.assertEqual(checked["merged"], [number], checked)
        for position, (name, path) in enumerate(self.sb.hosts.items(), 1):
            with mock.patch.dict(os.environ, self.sb.env(GATEKEEPER, name), clear=True), \
                    mock.patch.object(releasehost, "public", side_effect=self.public), \
                    mock.patch.object(releasehost, "reconcile_jobs") as jobs:
                machine = host.load()
                record = releasehost.enrollment_probe(machine, self.gh, self.policy)
                jobs.assert_called_with(repair=False)
                before = Path(path).read_bytes()
                with self.assertRaisesRegex(errors.KitError, "approval changed"):
                    releasehost.confirm_membership(self.policy, machine, dict(record, enrollment="0"*64))
                with self.assertRaisesRegex(errors.KitError, "not enabled"):
                    releasehost.confirm_membership(settings.load_text(ROLES + FIVE), machine, record)
                with mock.patch.object(releasehost, "enrolled_probe", return_value={}):
                    with self.assertRaises(errors.KitError):
                        releasehost.install_membership(self.policy, machine, record, None)
                self.assertEqual(before, Path(path).read_bytes())
                with mock.patch.object(releasehost, "enrolled_probe", return_value=record):
                    releasehost.install_membership(self.policy, machine, record, None)
                active = host.load()
                updated = releasehost.local_policy(active)
                self.assertEqual([r.name for r in active.repos()], CURRENT + [NEW])
                self.assertEqual(updated.option("release-repos"), ",".join(CURRENT + [NEW]))
                self.assertIsNone(admission.latest(updated, active, self.gh))
                project = runner.Workspace(NEW, self.gh, active)
                project.fetch()
                registry = hosts.register(project.git_dir, name, sys.platform, self.gh.git_env())
                self.assertEqual(registry["active"], self.plan.primary)
                admission.report_host(project, registry)
                admission.report_host(project, registry)
                self.assertEqual(sum("kit:enrollment-host " in c["body"] for c in self.gh.list_comments(REPO, self.issue)), position)
                self.assertEqual(rollout.Release.from_settings(updated, "a"*40, "release-2", "sha256:" + "c"*64).repos,
                                 tuple(CURRENT + [NEW]))
