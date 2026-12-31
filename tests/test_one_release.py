"""Exercise the release with a local Agent, GitHub, Gatekeeper, reviewer and service fixture."""
import contextlib
import io
import json
import os
import shutil
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from harness import SandboxTest, git, pyz
from kit import commands, errors, host, lockfile, preflight, releasehost, rollout, runner, tofix
from kit.settings import load_text
from proofs.release_door import DOOR, python39_shim, scratch_files
from verify import REPO, GATEKEEPER
from test_publish_release import FakeReleases, publish_release

OPTIONS = """option release-source org/app
option release-repos org/app
option release-hosts wsl-a
"""
POLICY = load_text("role owner github=owner\nrole agent github=agent\n" + OPTIONS + DOOR)


class ProbeOutputTest(unittest.TestCase):
    def test_pin_warning_does_not_pollute_the_updaters_json(self):
        warning = "main: GitHub has no push record for the Owner override abc123"
        machine = mock.Mock()
        machine.role_of_current_user.return_value = "gatekeeper"

        def noisy_probe(*args):
            print(warning, flush=True)
            return record

        for record in ({"tag": "release-2"}, {}):
            output, diagnostics = io.StringIO(), io.StringIO()
            with mock.patch.object(host, "load", return_value=machine), mock.patch.object(commands, "load", return_value=POLICY), \
                    mock.patch.object(commands.github, "for_role"), mock.patch.object(releasehost, "probe", noisy_probe), \
                    contextlib.redirect_stdout(output), contextlib.redirect_stderr(diagnostics):
                self.assertEqual(commands.cli.main(["host", "release-probe"]), 0)
            self.assertEqual(json.loads(output.getvalue()), record)
            self.assertIn(warning, diagnostics.getvalue())

    def test_console_descriptors_are_rejected_before_checking_pins(self):
        machine = mock.Mock()
        machine.role_of_current_user.return_value = "gatekeeper"
        with mock.patch.object(host, "load", return_value=machine):
            for descriptor in (0, 1, 2):
                with self.assertRaisesRegex(errors.KitError, "separate descriptor"):
                    commands.cmd_release_probe(mock.Mock(result_fd=descriptor))

    def run_child(self, script):
        account = SimpleNamespace(uid=501, gid=502, home="/", name="test-gatekeeper")
        run = subprocess.run

        def as_test_user(args, **options):
            self.assertEqual(options.pop("user"), account.uid)
            self.assertEqual(options.pop("group"), account.gid)
            self.assertEqual(options.pop("extra_groups"), [])
            return run(args, stderr=subprocess.PIPE, **options)

        with tempfile.TemporaryDirectory() as folder:
            child = Path(folder, "probe.py")
            child.write_text("import os, sys\nsys.path.insert(0, %r)\n" % str(Path(commands.__file__).resolve().parents[1]) + script)
            with mock.patch.object(releasehost, "BOOTSTRAP", str(child)), mock.patch.object(subprocess, "run", as_test_user):
                return releasehost.enrolled_probe(account)

    def test_private_result_survives_noise_from_other_programs(self):
        script = """
import subprocess
from unittest import mock
from kit import commands, releasehost

def probe(*args):
    if os.get_inheritable(int(sys.argv[-1])):
        raise RuntimeError("child tools could inherit the result descriptor")
    print("checking pins")
    subprocess.run([sys.executable, "-c", 'print(123)'], check=True)
    return expected

machine = mock.Mock()
machine.role_of_current_user.return_value = "gatekeeper"
with mock.patch.object(commands.hostmod, "load", return_value=machine), mock.patch.object(commands, "load"), \\
        mock.patch.object(commands.github, "for_role"), mock.patch.object(releasehost, "probe", probe):
    status = commands.cli.main(sys.argv[1:])
print('{"tag":"release-999"}')
sys.exit(status)
"""
        for record in ({"tag": "release-2"}, {}):
            self.assertEqual(self.run_child("expected = %r\n" % record + script), record)

    def test_invalid_result_never_falls_back_to_console_json(self):
        for payload, status in ((b"", 0), (b"warning", 0), (b"{}{}", 0), (b"[]", 0), (b" " * 4096 + b"{}", 0), (b"{}", 1)):
            with self.subTest(size=len(payload), status=status), self.assertRaises(errors.KitError):
                self.run_child("print('{}')\nos.write(int(sys.argv[-1]), %r)\nsys.exit(%d)" % (payload, status))


class ApprovalTest(unittest.TestCase):
    def test_legacy_pin_keeps_every_line_readable_by_the_old_parser(self):
        ws = mock.Mock(repo=REPO, target="main")
        ws.gh.find_pr.return_value = None
        ws.gh.create_pr.return_value = 1
        names = ["Plan first", "Design first"] + [name for name, _ in preflight.HABITS[1:]]
        ws.show.return_value = "\n".join("%d. **%s:** habit" % row for row in enumerate(names, 1))
        with mock.patch.object(rollout.gitutil, "show_bytes", return_value=b"archive"):
            rollout.open_pin(ws, self.plan, "e" * 40, b"archive")
        body = ws.gh.create_pr.call_args.args[-1]
        self.assertIn("Peer review (fresh session): skipped: pending:", body)
        lines = [line for line in preflight.mark_lines(body) if line]
        self.assertEqual(len(lines), len(names))
        for name, line in zip(names, lines):
            self.assertIn(name + ": ", line)
            self.assertRegex(line, r": (applied|skipped|waived): ")

    def setUp(self):
        self.plan = rollout.Release.from_settings(POLICY, "a" * 40, "release-2", "sha256:" + "b" * 64)
        self.request = dict(author="agent", id=1, body=self.plan.request())
        self.yes = dict(author="owner", id=2, body="kit door yes " + self.plan.identity)

    def test_owner_must_approve_the_exact_request_after_it_is_posted(self):
        self.assertEqual(list(rollout.authorized(POLICY, [self.request, self.yes])), [(self.plan, 1, 2)])
        for bad in (dict(author="agent"), dict(edited=True), dict(body="kit door yes release-tag")):
            self.assertFalse(list(rollout.authorized(POLICY, [self.request, {**self.yes, **bad}])))
        self.assertFalse(list(rollout.authorized(POLICY, [self.yes, self.request])))
        for change in (dict(commit="f"*40), dict(tag="release-3"), dict(checksum="sha256:" + "c"*64),
                       dict(repos=("org/app", "org/extra")), dict(hosts=("mac",))):
            request = dict(self.request, body=self.plan._replace(**change).request())
            self.assertFalse(list(rollout.authorized(POLICY, [request, self.yes])))

    def test_host_refuses_wrong_identity_tag_and_scope(self):
        machine = mock.Mock()
        machine.repos.return_value = [mock.Mock()]
        machine.repos.return_value[0].name = REPO
        machine.name.return_value = "wsl-a"
        record = dict(tag=self.plan.tag, checksum=self.plan.checksum, commit=self.plan.commit, approval=2, issue=1)
        response = dict(user={"login": "owner"}, created_at=1, updated_at=1, body=self.yes["body"],
                        issue_url="https://api.github.com/repos/org/app/issues/1")
        def confirm(reply=response, commit=self.plan.commit):
            with mock.patch.object(releasehost, "public", side_effect=[reply, {"object": {"sha": commit}}, {"tag_name": self.plan.tag}]):
                return releasehost.confirm(POLICY, machine, record)
        self.assertEqual(confirm(), self.plan)
        with self.assertRaises(errors.KitError):
            confirm(dict(response, user={"login": "agent"}))
        with self.assertRaises(errors.KitError):
            confirm(commit="d"*40)
        command = "kit acknowledge release-audit " + "9" * 64
        acknowledgment = dict(response, body=command)
        scoped = dict(record, command=command, acknowledgment=3)
        with mock.patch.object(releasehost, "public", side_effect=[response, acknowledgment, {"object": {"sha": self.plan.commit}},
                                                                  {"tag_name": self.plan.tag}]):
            self.assertEqual(releasehost.confirm(POLICY, machine, scoped), self.plan)
        for invalid in (dict(updated_at=2), dict(user={"login": "agent"}), dict(body=command+"0"), dict(issue_url="other")):
            with mock.patch.object(releasehost, "public", side_effect=[response, dict(acknowledgment, **invalid)]), \
                    self.assertRaises(errors.KitError):
                releasehost.confirm(POLICY, machine, scoped)
        for change in ("approval", "tag", "pin"):
            state = [response, {"object": {"sha": self.plan.commit}}, {"tag_name": self.plan.tag}]
            def download(plan):
                if change == "approval":
                    state[0] = dict(response, body="withdrawn")
                elif change == "tag":
                    state[2] = {"tag_name": "release-3"}
                return b"fixture"
            with mock.patch.object(releasehost, "public", side_effect=lambda _, path: state[0 if "issues" in path else 1 if "git/ref" in path else 2]), \
                    tempfile.TemporaryDirectory() as folder, mock.patch.object(releasehost, "RECEIPT", str(Path(folder, "receipt"))), \
                    mock.patch.object(releasehost, "enrolled_probe", return_value={} if change == "pin" else record), \
                    mock.patch.object(rollout, "artifact", side_effect=download), mock.patch.object(releasehost, "apply") as apply:
                with self.assertRaises(errors.KitError):
                    releasehost.install_approved(POLICY, machine, record, self.plan, None)
                apply.assert_not_called()
                self.assertFalse(Path(folder, "receipt.failed").exists())
        machine.name.return_value = "unknown"
        with self.assertRaises(errors.KitError):
            confirm()

    def test_privileged_command_refuses_an_unenrolled_caller(self):
        with mock.patch.object(releasehost.subprocess, "run") as command, self.assertRaises(errors.KitError):
            releasehost.tick()
        command.assert_not_called()

    def test_host_never_executes_an_artifact_or_accepts_an_altered_copy(self):
        data = Path(pyz("release-2")).read_bytes()
        plan = self.plan._replace(checksum=lockfile.checksum(data))
        with tempfile.TemporaryDirectory() as folder:
            installed = Path(folder, "launcher")
            receipt = Path(folder, "receipt")
            old = Path(pyz("release-1")).read_bytes()
            installed.write_bytes(old)
            setup = mock.Mock(side_effect=OSError("job failed"))
            def apply(blob):
                releasehost.apply(plan, blob, str(installed), str(receipt), setup)
            with self.assertRaises(errors.KitError):
                apply(data + b"change")
            setup.assert_not_called()
            setup.side_effect = KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                apply(data)
            self.assertEqual(installed.read_bytes(), data)
            self.assertFalse(receipt.exists())
            releasehost.recover(str(installed), str(receipt))
            self.assertEqual(installed.read_bytes(), old)
            self.assertFalse(Path(str(receipt) + ".pending").exists())
            with self.assertRaises(KeyboardInterrupt):
                apply(data)
            setup.side_effect = OSError("job failed")
            with self.assertRaises(OSError):
                apply(data)
            self.assertEqual(installed.read_bytes(), old)
            self.assertFalse(receipt.exists())
            setup.side_effect = None
            apply(data)
            apply(data)
            self.assertEqual(setup.call_count, 5)
            self.assertEqual(installed.read_bytes(), data)
            self.assertFalse(Path(str(receipt) + ".rollback").exists())
            installed.write_bytes(old)
            with self.assertRaises(errors.KitError):
                apply(data)


    def test_mac_dashboard_must_be_live_even_after_a_clean_exit(self):
        for status in ("0", "(never exited)"):
            job = "state = running\npid = 456\nlast exit code = " + status
            listener = mock.Mock(stdout=b"456\n")
            results = [mock.Mock(stdout=job), listener, mock.Mock(stdout=b"token needed\n403"), listener]
            with mock.patch.object(releasehost.subprocess, "run", side_effect=results):
                releasehost.check_execution("macos", "dashboard", ["fixture"])
            with mock.patch.object(releasehost.subprocess, "run", return_value=mock.Mock(stdout=job.replace("running", "waiting"))):
                with self.assertRaisesRegex(errors.KitError, "not running"):
                    releasehost.check_execution("macos", "dashboard", ["fixture"])

    def test_mac_dashboard_requires_a_stable_responding_replacement_after_pin_change(self):
        running = "state = running\npid = 456\nlast exit code = 75\n"

        def check(output=running, uptime="02:00", response=b"token needed\n403", before=b"456\n", after=b"456\n"):
            owners = iter([before, after])
            def probe(command, **kwargs):
                if command == ["fixture"]:
                    return mock.Mock(stdout=output)
                if command[0] == "/bin/ps":
                    self.assertIn("456", command)
                    return mock.Mock(stdout=uptime)
                if command[0] == "/usr/sbin/lsof":
                    self.assertIn("456", command)
                    self.assertIn("-iTCP@127.0.0.1:8765", command)
                    return mock.Mock(stdout=next(owners))
                self.assertEqual(command[0], "/usr/bin/curl")
                self.assertEqual(command[-1], "http://127.0.0.1:8765/")
                return mock.Mock(stdout=response)
            with mock.patch.object(releasehost.subprocess, "run", side_effect=probe) as commands:
                releasehost.check_execution("macos", "dashboard", ["fixture"])
                self.assertEqual([Path(call.args[0][0]).name for call in commands.call_args_list],
                                 ["fixture", "ps", "lsof", "curl", "lsof"])

        for status in ("75", "75: EX_TEMPFAIL"):
            job = running.replace("75", status)
            check(job)
            check(job.replace("code", "status"), "1-00:00:03")
            for change in (dict(before=b"457\n"), dict(after=b"457\n"), dict(uptime="01:59"), dict(response=b"unrelated\n403")):
                with self.subTest(status=status, change=change), self.assertRaises(errors.KitError):
                    check(job, **change)
            with mock.patch.object(releasehost.subprocess, "run", return_value=mock.Mock(stdout=job)), self.assertRaises(errors.KitError):
                releasehost.check_execution("macos", "poll", ["fixture"])
        for change in (dict(output=running.replace("running", "waiting")), dict(output=running.replace("pid = 456", "")),
                       dict(output=running.replace("75", "1")), dict(output=running + "last terminating signal = 9"),
                       dict(output=running.replace("75", "78: EX_CONFIG")), dict(output=running.replace("75", "750")),
                       dict(uptime="unknown"), dict(response=b"token needed\n200")):
            with self.subTest(change=change), self.assertRaises(errors.KitError):
                check(**change)

    def test_dashboard_timeout_rolls_back_and_a_healthy_retry_installs(self):
        data = Path(pyz("release-2")).read_bytes()
        plan = self.plan._replace(checksum=lockfile.checksum(data))
        old = Path(pyz("release-1")).read_bytes()
        running = mock.Mock(stdout="state = running\npid = 456\nlast exit code = 75: EX_TEMPFAIL")
        uptime = mock.Mock(stdout="05:00")
        listener = mock.Mock(stdout=b"456\n")
        results = [running, uptime, listener, subprocess.TimeoutExpired("curl", 5),
                   running, uptime, listener, mock.Mock(stdout=b"token needed\n403"), listener]
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(releasehost.subprocess, "run", side_effect=results):
            installed, receipt = Path(folder, "launcher"), Path(folder, "receipt")
            installed.write_bytes(old)

            def verify_dashboard():
                releasehost.check_execution("macos", "dashboard", ["fixture"])

            with self.assertRaisesRegex(errors.KitError, "health check"):
                releasehost.apply(plan, data, str(installed), str(receipt), verify_dashboard)
            self.assertEqual(installed.read_bytes(), old)
            self.assertFalse(receipt.exists())
            releasehost.apply(plan, data, str(installed), str(receipt), verify_dashboard)
            self.assertEqual(installed.read_bytes(), data)
            self.assertEqual(receipt.read_text(), plan.identity)

    def test_failed_last_job_is_unhealthy_even_when_scheduled(self):
        for system, output in (("macos", "last exit code = 1"), ("linux", "exit-code")):
            with mock.patch.object(releasehost.subprocess, "run", return_value=mock.Mock(stdout=output)):
                with self.assertRaisesRegex(errors.KitError, "last execution"):
                    releasehost.check_execution(system, "poll", ["fixture"])


    def test_already_installed_bytes_get_the_same_rollback_protection(self):
        with tempfile.TemporaryDirectory() as folder:
            installed = Path(folder, "kit")
            receipt = str(Path(folder, "receipt"))
            for version in ("release-2", "release-3"):
                data = Path(pyz(version)).read_bytes()
                installed.write_bytes(data)
                plan = self.plan._replace(tag=version, checksum=lockfile.checksum(data))
                releasehost.apply(plan, data, str(installed), receipt, lambda: None)
                self.assertEqual(Path(receipt + ".history").read_text(), plan.identity)
            Path(receipt).unlink()
            installed.write_bytes(Path(pyz("release-1")).read_bytes())
            with self.assertRaisesRegex(errors.KitError, "receipt"):
                releasehost.apply(plan, data, str(installed), receipt, lambda: None)

    def test_changed_job_requires_admin_review(self):
        with tempfile.TemporaryDirectory() as folder:
            job = Path(folder, "fixture.timer")
            system = mock.Mock()
            system.name = "linux"
            system.job_files.return_value = ({str(job): "fixture"}, [])
            with mock.patch.object(releasehost.hostsetup, "host_os", return_value=system), \
                    mock.patch.object(releasehost.hostsetup, "run_commands"), mock.patch.object(releasehost.subprocess, "run", return_value=mock.Mock(stdout="success")):
                releasehost.reconcile_jobs()
                self.assertEqual(job.read_text(), "fixture")
                job.write_text("unexpected")
                with self.assertRaises(errors.KitError):
                    releasehost.reconcile_jobs(repair=False)


class RoundTripTest(SandboxTest):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        tool = Path(folder.name, "review")
        self.question = Path(folder.name, "review.question")
        tool.write_text("""instructions=$(cat)
if test -f changes.patch; then
    echo "$instructions" | grep -q 'Do not search unchanged code' || exit 1
    grep -q 'No code changes' changes.patch && grep -q 'checksum matches' history.md || exit 1
elif test -f "$0.question" && test -f diff.patch; then
    printf '%s' '{"session_id":"first","result":"## Implementation review\\nBLOCKER: Verify checksum\\n## Design review\\nOK\\nVERDICT: changes"}'
    exit
fi
printf '%s' '{"session_id":"fresh","result":"## Implementation review\\nOK\\n## Design review\\nOK\\nVERDICT: approve"}'
""")
        self.others = ["org/" + name for name in "bcde"]
        options = OPTIONS.replace("release-repos org/app", "release-repos " + ",".join([REPO] + self.others))
        self.extra_settings = options.replace("wsl-a", "wsl-a,wsl-b") + DOOR + 'reviewer codex run="sh %s" version="echo 1.0" trusted=no\n' % tool
        self.extra_files = scratch_files()
        super().setUp()

    def test_release_and_pin(self):
        sb = self.sb
        sb.add_host("wsl-b")
        state = json.loads(Path(sb.state).read_text())
        for repo in self.others:
            path = str(Path(sb.dir, "github", repo + ".git"))
            shutil.copytree(sb.base, path)
            state["repos"][repo] = dict(state["repos"][REPO], path=path)
            for config in sb.hosts.values():
                with open(config, "a") as handle:
                    handle.write("repo %s target=main\n" % repo)
        Path(sb.state).write_text(json.dumps(state))
        sb.branch("source")
        sb.commit({"docs/API.md": "# Revised API\n"}, "Prepare source")
        number = sb.open_pr("Prepare source")
        sb.approve(number)
        first = sb.poll()
        self.assertIn(number, first["merged"], first)
        tip = sb.main_tip()
        git(["tag", "release-1", tip], sb.base)
        sb.branch("request")
        with mock.patch.dict(os.environ):
            python39_shim(sb.dir)
            result = sb.kit_run(["release"], sb.agent, "agent")
        identity = re.search("kit door yes ([a-f0-9]{64})", result.stdout)[1]
        gh = sb.fake(GATEKEEPER)
        issue = gh.find_issue(REPO, rollout.doors.ISSUE_TITLE)
        with mock.patch.dict(os.environ, sb.env(GATEKEEPER), clear=True):
            machine = host.load()
            ws = runner.Workspace(REPO, gh, machine)
            ws.fetch()
            policy = ws.settings_at(tip)
            self.assertEqual(runner.release_tags(ws, policy, tip), [])
            owner = sb.fake("owner")
            approval = owner.add_comment(REPO, issue, "kit door yes " + identity)
            post = gh.add_comment
            def withdraw(*args):
                post(*args)
                owner.edit_own_comment(REPO, approval, "withdrawn")
            with mock.patch.object(gh, "add_comment", side_effect=withdraw), mock.patch.object(gh, "create_tag") as create:
                with self.assertRaisesRegex(errors.KitError, "withdrawn"):
                    runner.release_tags(ws, policy, tip)
                create.assert_not_called()
            owner.add_comment(REPO, issue, "kit door yes " + identity)
            with mock.patch.object(gh, "add_comment", wraps=post) as intent, \
                    mock.patch.object(rollout, "remote_ref", side_effect=lambda *_: "f"*40 if intent.called else tip), \
                    mock.patch.object(gh, "create_tag") as create:
                with self.assertRaisesRegex(errors.KitError, "main moved"):
                    runner.release_tags(ws, policy, tip)
                create.assert_not_called()
            with mock.patch.object(gh, "create_tag", side_effect=errors.KitError("offline")):
                with self.assertRaises(errors.KitError):
                    runner.release_tags(ws, policy, tip)
            with mock.patch.object(gh, "add_comment", side_effect=errors.KitError("lost result")):
                with self.assertRaises(errors.KitError):
                    runner.release_tags(ws, policy, tip)
            pending = next(rollout.authorized(policy, gh.list_comments(REPO, issue)))[0]
            newer = pending._replace(commit="f"*40)
            sb.fake("agent").add_comment(REPO, issue, newer.request())
            sb.fake("owner").add_comment(REPO, issue, "kit door yes " + newer.identity)
            with mock.patch.object(ws, "pin_commit", return_value="f"*40):
                self.assertTrue(rollout.tag_approved(ws, policy, gh.list_comments(REPO, issue), issue, "f"*40)[0]["ok"])
            self.assertEqual(runner.release_tags(ws, policy, tip), [])
            plan = rollout.published(gh, policy, machine, REPO)
            self.assertEqual(plan.identity, identity)
            stale = plan._replace(commit="b"*40, tag="release-3")
            sb.fake("agent").add_comment(REPO, issue, stale.request())
            sb.fake("owner").add_comment(REPO, issue, "kit door yes " + stale.identity)
            self.assertEqual(rollout.published(gh, policy, machine, REPO), plan)
            git(["fetch", "upstream", "tag", plan.tag], sb.agent)
            releases = FakeReleases()
            dist = os.path.join(sb.dir, "dist")
            publish_release.build_twice(sb.agent, plan.tag, dist, sys.executable)
            with mock.patch.object(publish_release, "door_record", side_effect=[plan.checksum, None]):
                with self.assertRaisesRegex(errors.KitError, "changed during publication"):
                    publish_release.publish(sb.agent, plan.tag, False, "", policy, gh, REPO, releases, dist, say=lambda line: None)
                self.assertFalse(releases.calls)
            for _ in range(2):
                publish_release.publish(sb.agent, plan.tag, False, "", policy, gh, REPO, releases, dist, say=lambda line: None)
            self.assertEqual(len(releases.calls), 1)
            data = releases.published[plan.tag]["kit.pyz"]
            with mock.patch.object(rollout.upgrade, "fetch", return_value=b"altered"):
                with self.assertRaises(errors.KitError):
                    rollout.pin(ws, policy, plan)
            with mock.patch.object(rollout.upgrade, "fetch", return_value=data):
                with mock.patch.object(gh, "create_pr", side_effect=errors.KitError("offline")):
                    with self.assertRaises(errors.KitError):
                        rollout.pin(ws, policy, plan)
                ws.fetch()
                with ws.worktree("advance", tip) as folder:
                    Path(folder, "unrelated").write_text("intervening change")
                    git(["add", "unrelated"], folder)
                    git(["commit", "-qm", "advance"], folder)
                    with mock.patch.object(ws, "tip", return_value=git(["rev-parse", "HEAD"], folder)), \
                            mock.patch.object(ws, "pin_commit", return_value=git(["rev-parse", "HEAD"], folder)), \
                            mock.patch.object(rollout, "open_pin", return_value="resumed"):
                        self.assertEqual(rollout.pin(ws, policy, plan), "resumed")
                opened = rollout.pin(ws, policy, plan)
                self.assertEqual(rollout.pin(ws, policy, plan), opened)
                pin = gh.find_pr(REPO, plan.branch)
                self.assertIn("Peer review (fresh session): pending:", pin["body"])
                self.assertNotIn("Clean up old patterns:", pin["body"])
                with self.assertRaisesRegex(errors.KitError, "committed archive"):
                    rollout.open_pin(ws, plan, pin["head_sha"], b"wrong download")
                digest = lockfile.checksum(data).split(":")[1]
                url = "https://github.com/%s/releases/download/%s/kit.pyz" % (REPO, plan.tag)
                self.assertIn("curl -fsSL %s | shasum -a 256\n%s  -" % (url, digest), pin["body"])
                self.assertIn("git show %s:kit.pyz | shasum -a 256\n%s  -" % (pin["head_sha"], digest), pin["body"])
                self.assertIn("git show %s:kit.lock | grep '^checksum='\nchecksum=%s" %
                              (pin["head_sha"], plan.checksum), pin["body"])
                ws.fetch()
                with self.assertRaises(errors.KitError):
                    releasehost.checked_pins(machine, gh, policy, plan)
                with self.assertRaises(errors.KitError):
                    runner.merge(ws, pin["number"])
                with ws.worktree("negative", pin["head_sha"]) as folder:
                    git(["update-index", "--chmod=+x", "kit.lock"], folder)
                    with self.assertRaises(errors.KitError):
                        rollout.matching_files(ws, tip, git(["write-tree"], folder), plan)
                    git(["restore", "--staged", "kit.lock"], folder)
                    for name in ("kit.lock", "kit.pyz", "unexpected"):
                        with open(os.path.join(folder, name), "ab") as handle:
                            handle.write(b"bad")
                        git(["add", name], folder)
                        with self.assertRaises(errors.KitError):
                            rollout.matching_files(ws, tip, git(["write-tree"], folder), plan)
                        git(["restore", "--staged", name], folder)
                self.question.touch()
                read_pr = gh.get_pr
                with mock.patch.object(gh, "get_pr", side_effect=lambda *args: dict(read_pr(*args), base_sha="0"*40)):
                    result = runner.check_pr(ws, machine, pin["number"], False)
                    self.assertIn("[Full check results]", gh.get_pr(REPO, pin["number"])["body"])
                self.assertTrue(result["checked"][0]["ok"], result)
                with self.assertRaisesRegex(errors.KitError, "every configured reviewer"):
                    runner.merge(ws, pin["number"])
                body = gh.find_comment(REPO, pin["number"], tofix.MARKER)["body"]
                finding, = tofix.open_ids(body)
                box = gh.find_comment(REPO, pin["number"], preflight.SIGN_OFF_MARKER)["body"]
                self.assertIn(finding, box)
                self.assertIn("[Full check results]", box)
                self.assertNotIn("changed after the full check", box)
                sb.fake("agent").add_comment(REPO, pin["number"], "kit answer %s: won't fix: checksum matches" % finding)
                with mock.patch.object(tofix, "answer_quiet", return_value=0):
                    runner.check_pr(ws, machine, pin["number"], False)
                    runner.check_pr(ws, machine, pin["number"], False)
                self.assertEqual(runner.review_round(ws, pin), 2)
                self.assertEqual(runner.reviews_for(ws, pin, tip)[0]["verdict"], "approve")
                self.assertNotIn(finding, gh.find_comment(REPO, pin["number"], preflight.SIGN_OFF_MARKER)["body"])
                self.question.unlink()
                with mock.patch.object(runner, "reviews_for", return_value=[]), self.assertRaises(errors.KitError):
                    runner.merge(ws, pin["number"])
                with mock.patch.object(gh, "reviews", return_value=[dict(user="owner", state="CHANGES_REQUESTED")]):
                    with self.assertRaisesRegex(errors.KitError, "Owner review"):
                        runner.merge(ws, pin["number"])
                with mock.patch.object(runner, "advisory_readiness", return_value=[dict(ok=False)]):
                    with self.assertRaisesRegex(errors.KitError, "readiness"):
                        runner.merge(ws, pin["number"])
                with mock.patch.object(rollout, "published", side_effect=[plan, None]):
                    with self.assertRaisesRegex(errors.KitError, "no matching approved release"):
                        runner.merge(ws, pin["number"])
                with mock.patch.object(runner, "advisory_readiness", return_value=[]) as final_check:
                    def late_veto(*args):
                        return [dict(user="owner", state="CHANGES_REQUESTED")] if final_check.called else []
                    with mock.patch.object(gh, "reviews", side_effect=late_veto):
                        with self.assertRaisesRegex(errors.KitError, "Owner review"):
                            runner.merge(ws, pin["number"])
                for failure in (dict(checked=[dict(pr=pin["number"], ok=False)]), dict(failed_children=[pin["number"]])):
                    rollout.report(ws, plan, policy, dict(release_pin=opened, merged=[], **failure))
                    self.assertIn("blocked", gh.list_comments(REPO, issue)[-1]["body"])
                runner.merge(ws, pin["number"])
                rollout.report(ws, plan, policy, dict(release_pin="pinned"))
                self.assertIn("merged", gh.list_comments(REPO, issue)[-1]["body"])
                self.assertEqual(rollout.pin(ws, policy, plan), "pinned")
                with mock.patch.dict(os.environ, sb.env(GATEKEEPER, "wsl-b"), clear=True):
                    standby = host.load()
                tips = {}
                for repo in self.others:
                    project = runner.Workspace(repo, gh, machine)
                    project.fetch()
                    runner.hosts.register(project.git_dir, machine.name(), sys.platform, env=gh.git_env())
                    rollout.pin(project, policy, plan)
                    number = gh.find_pr(repo, plan.branch)["number"]
                    if repo == self.others[-1]:
                        with mock.patch.object(runner, "advisory_readiness", return_value=[dict(ok=False)]):
                            failed = runner.check_pr(project, machine, number, True)
                        self.assertFalse(failed["merged"])
                        self.assertIn("readiness", str(failed.get("waiting")), failed)
                        for current in (machine, standby):
                            with self.assertRaises(errors.KitError):
                                releasehost.checked_pins(current, gh, policy, plan)
                    checked = runner.check_pr(project, machine, number, True)
                    self.assertEqual(checked["merged"], [number], checked)
                    tips[repo] = project.tip()
                for current in (machine, standby):
                    releasehost.checked_pins(current, gh, policy, plan)
                for repo, merged_tip in tips.items():
                    project = runner.Workspace(repo, gh, machine)
                    project.fetch()
                    self.assertEqual(rollout.pin(project, policy, plan, [dict(ok=False)]), "pinned")
                    self.assertEqual(project.tip(), merged_tip)
                record = releasehost.probe(machine, gh, policy)
                self.assertEqual(record["tag"], plan.tag)
                receipt = os.path.join(sb.dir, "receipt")
                installed = os.path.join(sb.dir, "installed")
                Path(installed).write_bytes(Path(sb.kit).read_bytes())
                with mock.patch.object(releasehost, "RECEIPT", receipt), mock.patch.object(releasehost, "LAUNCHER", installed):
                    releasehost.apply(plan, data, installed, receipt, lambda: None)
                    with mock.patch.object(releasehost, "reconcile_jobs", side_effect=[OSError("disabled"), None]):
                        self.assertTrue(releasehost.probe(machine, gh, policy))
                        self.assertIn("need repair", gh.list_comments(REPO, issue)[-1]["body"])
                        self.assertEqual(releasehost.probe(machine, gh, policy), {})
                    self.assertIn("verified on wsl-a", gh.list_comments(REPO, issue)[-1]["body"])
                    Path(receipt).unlink()
                    Path(installed).write_bytes(Path(sb.kit).read_bytes())
                    for _ in range(2):
                        with self.assertRaisesRegex(errors.KitError, "receipt"):
                            releasehost.probe(machine, gh, policy)
                        with self.assertRaisesRegex(errors.KitError, "receipt"):
                            releasehost.apply(plan, data, installed, receipt, lambda: None)
                        self.assertEqual(Path(installed).read_bytes(), Path(sb.kit).read_bytes())
                    self.assertIn("unverified", gh.list_comments(REPO, issue)[-1]["body"])
                    Path(receipt).write_text(plan.identity)
                    with mock.patch.object(releasehost, "checked_pins", side_effect=errors.KitError("still awaits its pin")):
                        with self.assertRaises(errors.KitError):
                            releasehost.probe(machine, gh, policy)
                        self.assertIn("needs a pin", gh.list_comments(REPO, issue)[-1]["body"])
                    Path(installed).write_bytes(Path(sb.kit).read_bytes())
                    with self.assertRaisesRegex(errors.KitError, "rolled back"):
                        releasehost.probe(machine, gh, policy)
                    self.assertIn("launcher check", gh.list_comments(REPO, issue)[-1]["body"])
            agent = sb.fake("agent")
            request = agent.find_comment(REPO, issue, rollout.MARKER + plan.identity, "agent")
            agent.edit_own_comment(REPO, request["id"], request["body"].split("\n", 1)[1])
            with self.assertRaisesRegex(errors.KitError, "original rollout approval"):
                publish_release.door_record(gh, REPO, policy, plan.tag, tip)
