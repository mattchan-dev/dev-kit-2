"""A merge-only job shares the poll's verdict, locks, review gate and proof history."""
import json
import os
import plistlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from harness import KIT_USERS, Sandbox, SandboxTest, git
from kit import errors, host, hosts, hostsetup, queues, runner
from verify import GATEKEEPER, REPO


def merge_job(sb, name=None):
    proc = sb.kit_run(["runner", "merge-ready", "--all"], sb.dir, GATEKEEPER, host=name)
    return json.loads(proc.stdout.splitlines()[-1])


class MergeReadyTest(SandboxTest):
    def open_change(self, name):
        self.sb.branch(name)
        self.sb.commit({"app/%s.py" % name: "X = 1\n"}, name)
        return self.sb.open_pr(name)

    def test_approval_during_another_repos_check_merges_once_without_waiting_for_its_slot(self):
        sb = self.sb
        number = self.open_change("ready")
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": True}])
        self.assertIn("approval", merge_job(sb)["waiting"][0]["why"])
        busy = Sandbox()
        self.addCleanup(busy.cleanup)
        started = os.path.join(busy.dir, "started")
        release = os.path.join(busy.dir, "release")
        busy.branch("busy")
        busy.commit({"tests/run.sh": "touch %s\nwhile [ ! -e %s ]; do sleep 0.1; done\n" % (started, release)}, "Wait for release")
        busy.open_pr("Wait for release")
        env = busy.env(GATEKEEPER, KIT_QUEUE_DIR=sb.env(GATEKEEPER)["KIT_QUEUE_DIR"])
        with subprocess.Popen([sys.executable, busy.kit, "runner", "poll", "--all"], cwd=busy.dir, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as poll:
            try:
                deadline = time.monotonic() + 30
                while not os.path.exists(started) and poll.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(os.path.exists(started))
                sb.approve(number)
                result = subprocess.run([sys.executable, sb.kit, "runner", "merge-ready", "--repo", REPO],
                                        cwd=sb.dir, env=sb.env(GATEKEEPER), capture_output=True, text=True, timeout=20, check=True)
                self.assertEqual(json.loads(result.stdout.splitlines()[-1])["merged"], [number])
                self.assertIsNone(poll.poll())
                self.assertEqual(merge_job(sb)["merged"], [])
            finally:
                open(release, "w").close()
                output, errors = poll.communicate(timeout=30)
            self.assertEqual(poll.returncode, 0, output + errors)

    def test_editing_the_explanation_keeps_checked_results_through_an_immediate_merge(self):
        sb = self.sb
        number = self.open_change("explain")
        sb.poll()
        read = sb.fake("x")
        before = read.get_pr(REPO, number)
        link = "[Full check results]"
        self.assertIn(link, before["body"])
        sb.kit_run(["pr", "--description", "A clearer explanation.", "--session", "test:session-1"], sb.agent, "agent")
        after = read.get_pr(REPO, number)
        self.assertEqual(before["head_sha"], after["head_sha"])
        self.assertIn(link, after["body"])
        self.assertIn("A clearer explanation.", after["body"])
        sb.approve(number)
        self.assertEqual(merge_job(sb)["merged"], [number])

    def test_skips_busy_standby_failed_missing_or_updated_pr(self):
        sb = self.sb
        number = self.open_change("ready")
        sb.add_host("other")
        sb.poll()
        sb.approve(number)
        self.assertTrue(merge_job(sb, "other")["standby"])
        with mock.patch.dict(os.environ, sb.env(GATEKEEPER), clear=True):
            ws = runner.Workspace(REPO, sb.fake(GATEKEEPER), host.load())
            with runner.pr_lock(ws, number) as mine:
                self.assertTrue(mine)
                self.assertEqual(merge_job(sb)["merged"], [])
            key = next(iter(ws.load_state()["verdicts"]))
            ws.update_state(lambda state: state["verdicts"][key].update(ok=False))
            self.assertEqual(merge_job(sb)["merged"], [])
            ws.update_state(lambda state: state["verdicts"][key].update(ok=True))
            sb.commit({"app/ready.py": "X = 2\n"}, "Change the head")
            git(["push", "-q", "origin", "HEAD"], sb.agent)
            sb.approve(number)
            self.assertEqual(merge_job(sb)["merged"], [])
            self.assertEqual(list(ws.load_state()["verdicts"]), [key])

    def test_both_mergers_share_a_lock_and_a_moved_target_needs_a_new_check(self):
        sb = self.sb
        numbers = [self.open_change(name) for name in ("one", "two")]
        sb.poll()
        for number in numbers:
            sb.approve(number)
        with mock.patch.dict(os.environ, sb.env(GATEKEEPER), clear=True):
            ws = runner.Workspace(REPO, sb.fake(GATEKEEPER), host.load())
            with runner.pr_lock(ws, numbers[0]):
                manual = sb.kit_run(["merge", "--repo", REPO, "--pr", str(numbers[0])], sb.dir, GATEKEEPER, check=False)
                self.assertIn("already being checked or merged", manual.stderr)
                self.assertEqual(merge_job(sb)["merged"], [numbers[1]])
            self.assertEqual(merge_job(sb)["merged"], [])
            polled = sb.poll()
            self.assertEqual(polled["checked"], [{"pr": numbers[0], "ok": True}])
            self.assertEqual(polled["merged"], [numbers[0]])


class CheckDeadlineTest(SandboxTest):
    extra_settings = 'feature "greeting" proof="python3 app/main.py" required=yes\n'
    extra_files = {"docs/GLOSSARY.md": "Greeting: the app says hello.\n"}

    def test_timeout_fails_the_pr_without_a_certificate_and_releases_the_slot(self):
        self.assert_timeout({"tests/run.sh": "sleep 20\n"})

    def test_timeout_stops_a_hanging_feature_proof(self):
        marker = os.path.join(self.sb.dir, "proof.pid")
        script = f"import os, time\nwith open({marker!r}, 'w') as f: f.write(str(os.getpid()))\ntime.sleep(30)\n"
        self.assert_timeout({"app/main.py": script})
        with open(marker) as handle:
            pid = int(handle.read())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def assert_timeout(self, changes):
        sb = self.sb
        sb.branch("hang")
        sb.commit(changes, "Slow check")
        number = sb.open_pr("Slow check")
        sb.approve(number)
        with mock.patch.dict(os.environ, sb.env(GATEKEEPER), clear=True), mock.patch.object(runner, "FULL_CHECK_SECONDS", 3):
            ws = runner.Workspace(REPO, sb.fake(GATEKEEPER), host.load())
            ws.fetch()
            pr = ws.gh.get_pr(REPO, number)
            record = runner.supervise(ws, pr, ws.tip(), ws.settings_at(ws.tip()), None)
            self.assertFalse(record["ok"])
            self.assertNotIn("certificate", record)
            self.assertIn("60 minutes", str(record["results"]))
            self.assertEqual(queues.held_rank(), 0)
            self.assertEqual(git(["for-each-ref", "refs/kit/pass-certificates/"], sb.base), "")


class JobRulesTest(unittest.TestCase):
    def test_launch_alarm_restores_the_deadline_handler(self):
        with runner.full_check_limit():
            handler = signal.getsignal(signal.SIGALRM)
            with queues.defer_launch_alarm():
                pass
            self.assertIs(signal.getsignal(signal.SIGALRM), handler)
            with self.assertRaises(runner.CheckExpired):
                signal.raise_signal(signal.SIGALRM)

    def test_alarm_during_launch_waits_for_the_process_handle_then_stops_the_group(self):
        launch = subprocess.Popen

        def expire_inside_launch(*args, **kwargs):
            proc = launch(*args, **kwargs)
            signal.raise_signal(signal.SIGALRM)
            return proc

        with tempfile.TemporaryDirectory() as folder:
            with runner.full_check_limit(), mock.patch.object(queues.subprocess, "Popen", expire_inside_launch):
                with self.assertRaises(runner.CheckExpired):
                    queues._run_capped(["sh", "-c", "sleep 0.2; touch late"], None, folder, None, None)
            time.sleep(0.5)
            self.assertFalse(os.path.exists(os.path.join(folder, "late")))

    def test_reader_setup_interruption_cannot_leave_a_running_command(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(queues.threading, "Thread", side_effect=runner.CheckExpired), self.assertRaises(runner.CheckExpired):
                queues._run_capped(["sh", "-c", "sleep 0.2; touch late"], None, folder, None, None)
            time.sleep(0.5)
            self.assertFalse(os.path.exists(os.path.join(folder, "late")))

    def test_a_child_holding_output_past_cleanup_cannot_earn_a_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            script = "import subprocess; subprocess.Popen(['sh', '-c', 'sleep 7.5; touch late'])"
            with mock.patch.object(runner, "FULL_CHECK_SECONDS", 7), runner.full_check_limit():
                code, output, _ = queues._run_capped([sys.executable, "-c", script], None, folder, None, None)
            time.sleep(3)
            self.assertFalse(os.path.exists(os.path.join(folder, "late")))
            self.assertNotEqual(code, 0)
            self.assertIn("output", output)

    def test_deadline_stops_the_group_even_after_its_leader_exits(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = os.path.join(folder, "late")
            script = "import subprocess; subprocess.Popen(['sh', '-c', 'sleep 1.5; touch late'])"
            with mock.patch.object(runner, "FULL_CHECK_SECONDS", 1), self.assertRaises(runner.CheckExpired), runner.full_check_limit():
                queues._run_capped([sys.executable, "-c", script], None, folder, None, None)
            time.sleep(0.8)
            self.assertFalse(os.path.exists(marker))

    def test_timeout_returns_while_a_detached_child_still_holds_stdout(self):
        script = ("import subprocess, time; "
                  "subprocess.Popen(['sleep', '9'], start_new_session=True); time.sleep(15)")
        started = time.monotonic()
        with mock.patch.object(runner, "FULL_CHECK_SECONDS", 1), self.assertRaises(runner.CheckExpired), runner.full_check_limit():
            queues._run_capped([sys.executable, "-c", script], None, None, None, None)
        self.assertLess(time.monotonic() - started, 5)

    def test_one_clock_for_multiple_commands_and_no_timer_left_behind(self):
        self.assertEqual(runner.FULL_CHECK_SECONDS, 3600)
        previous = signal.getsignal(signal.SIGALRM)
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(runner, "FULL_CHECK_SECONDS", 0.5):
            marker = os.path.join(folder, "orphan")
            with self.assertRaises(runner.CheckExpired), runner.full_check_limit():
                queues._run_capped(["sleep", "0.3"], None, None, None, None)
                queues._run_capped(["sh", "-c", "(trap '' TERM; sleep 0.4; touch %s) & wait" % marker], None, None, None, None)
            time.sleep(0.45)
            self.assertFalse(os.path.exists(marker))
        self.assertEqual(signal.getsignal(signal.SIGALRM), previous)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL)[0], 0)

    def test_both_schedulers_start_the_independent_job_every_two_minutes(self):
        files, _ = hostsetup.MacOS(KIT_USERS).job_files("python3")
        job = plistlib.loads(files["/Library/LaunchDaemons/dev.kit.merge-ready.plist"].encode())
        self.assertEqual(job["ProgramArguments"][-3:], ["runner", "merge-ready", "--all"])
        self.assertEqual(job["StartInterval"], 120)
        files, _ = hostsetup.Linux(KIT_USERS).job_files("python3")
        self.assertIn("runner merge-ready --all", files["/etc/systemd/system/kit-merge-ready.service"])
        self.assertIn("OnUnitActiveSec=120s", files["/etc/systemd/system/kit-merge-ready.timer"])

    def test_a_host_that_started_draining_cannot_take_a_merge(self):
        ws = mock.MagicMock()
        ws.host.name.return_value = "active"
        with mock.patch.object(runner.hosts, "load", return_value=({"active": "active", "state": "draining"}, None)):
            self.assertTrue(runner.merge_ready(ws)["standby"])
            summary = {}
            runner.try_merge(ws, 1, mock.Mock(), {}, summary)
            self.assertIn("draining", summary["waiting"][0]["why"])
            ws.record_proofs.assert_not_called()
            ws.gh.list_open_prs.assert_not_called()

    def test_a_failed_registry_fetch_never_reuses_the_last_active_host(self):
        with mock.patch.object(hosts.gitutil, "run", return_value=mock.Mock(returncode=1)), \
                mock.patch.object(hosts.gitutil, "rev", return_value="old"):
            with self.assertRaisesRegex(errors.KitError, "cached active host"):
                hosts.load("/repo")

    def test_sweep_locks_git_before_state_even_when_reverting(self):
        ws = mock.MagicMock()
        ws.update_state.side_effect = lambda update: update({})
        with mock.patch.object(runner, "auto_revert", return_value=["revert"]) as revert:
            self.assertEqual(runner.sweep(ws, {}), ["revert"])
            revert.assert_called_once_with(ws, {}, {})
        self.assertEqual([call[0] for call in ws.mock_calls],
                         ["git_lock", "git_lock().__enter__", "update_state", "git_lock().__exit__"])


class CompetingMergersTest(SandboxTest):
    extra_settings = 'feature "greeting" proof="python3 app/main.py | grep -q hello" required=yes\n'
    extra_files = {"docs/GLOSSARY.md": "Greeting: the app says hello.\n"}

    def test_poll_and_merge_ready_record_one_merge_and_one_proof(self):
        sb = self.sb
        sb.branch("greeting")
        sb.commit({"app/main.py": "print('hello there')\n"}, "Change the greeting")
        number = sb.open_pr("Change the greeting")
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": True}])
        sb.approve(number)
        with subprocess.Popen([sys.executable, sb.kit, "runner", "poll", "--all"], cwd=sb.dir,
                              env=sb.env(GATEKEEPER), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as poll:
            merged = merge_job(sb)["merged"]
            output, errors = poll.communicate(timeout=45)
        self.assertEqual(poll.returncode, 0, output + errors)
        self.assertEqual(merged + json.loads(output.splitlines()[-1])["merged"], [number])
        with mock.patch.dict(os.environ, sb.env(GATEKEEPER), clear=True):
            ws = runner.Workspace(REPO, sb.fake(GATEKEEPER), host.load())
            self.assertEqual([(p["feature"], p["pr"]) for p in ws.proof_history()], [("greeting", number)])
