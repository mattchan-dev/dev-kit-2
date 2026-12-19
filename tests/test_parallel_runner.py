"""Per-host queue slots, full checks side by side in one poll, `runner poll --all` with a hand-over, and run_tests.py."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from typing import Dict, List, Tuple
from unittest import mock

from harness import Sandbox, pyz

from kit import commands, dashboard, queues, runas, runner
from kit import host as hostmod
from kit.settings import parse_rows

HERE = os.path.dirname(os.path.abspath(__file__))


def host_with(text: str) -> hostmod.Host:
    return hostmod.Host(parse_rows(text, "host"))


STAMP = "python3 -c \"import sys, time; print(sys.argv[2], sys.argv[3], time.time(), file=open(sys.argv[1], 'a'))\" %s %s %s\n"


def timed_check(log: str, name: str) -> str:
    """tests/run.sh for a PR: write when its check starts and ends to log, taking 3 seconds."""
    return "#!/bin/sh\n" + STAMP % (log, name, "start") + "sleep 3\n" + STAMP % (log, name, "end") + \
        "python3 app/main.py >/dev/null && echo tests passed\n"


def read_spans(log: str) -> Dict[str, Tuple[float, float]]:
    found: Dict[str, Dict[str, float]] = {}
    with open(log) as handle:
        for line in handle:
            name, kind, at = line.split()
            found.setdefault(name, {})[kind] = float(at)
    return {name: (times["start"], times["end"]) for name, times in found.items()}


def two_prs_polled(heavy_slots: int, approve: bool = False) -> Tuple[Dict[str, Tuple[float, float]], List[dict], Sandbox]:
    """A sandbox with two open PRs whose checks each take 3 s, polled once on a host with heavy_slots, then once more.
    Returns each PR's check span, both poll summaries and the sandbox (the caller cleans it up)."""
    sb = Sandbox()
    log = os.path.join(sb.dir, "check-times.log")
    for name in ("first", "second"):
        sb.branch(name)
        sb.commit({"tests/run.sh": timed_check(log, name)}, "Time the %s check" % name)
        number = sb.open_pr("Time the %s check" % name)
        if approve:
            sb.approve(number)
    polls = [sb.poll(KIT_QUEUE_HEAVY_SLOTS=str(heavy_slots)), sb.poll(KIT_QUEUE_HEAVY_SLOTS=str(heavy_slots))]
    return read_spans(log), polls, sb


def overlapped(spans: Dict[str, Tuple[float, float]]) -> bool:
    return max(start for start, _ in spans.values()) < min(end for _, end in spans.values())


class SlotCountTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("KIT_QUEUE_HEAVY_SLOTS", "KIT_QUEUE_STANDARD_SLOTS", "KIT_QUEUE_EXPRESS_SLOTS"):
            os.environ.pop(name, None)

    def test_slots_follow_the_cores(self) -> None:
        table = {4: (1, 3), 8: (1, 3), 11: (1, 3), 12: (2, 3), 16: (2, 4), 18: (3, 4), 32: (3, 8), 64: (3, 16)}
        for cores, (heavy, standard) in table.items():
            with mock.patch("os.cpu_count", return_value=cores):
                self.assertEqual((queues.slots("heavy", host_with("")), queues.slots("standard", host_with(""))), (heavy, standard), cores)
                self.assertEqual(queues.slots("express", host_with("")), 15)

    def test_host_row_overrides_the_cores_and_env_wins(self) -> None:
        host = host_with("queue heavy slots=3\nqueue standard slots=6\n")
        with mock.patch("os.cpu_count", return_value=8):
            self.assertEqual((queues.slots("heavy", host), queues.slots("standard", host)), (3, 6))
            os.environ.update(KIT_QUEUE_HEAVY_SLOTS="1", KIT_QUEUE_STANDARD_SLOTS="5")
            self.assertEqual((queues.slots("heavy", host), queues.slots("standard", host)), (1, 5))

    def test_bad_values_fall_back(self) -> None:
        with mock.patch("os.cpu_count", return_value=16):
            self.assertEqual(queues.slots("heavy", host_with("queue heavy slots=lots\n")), 2)
            os.environ["KIT_QUEUE_HEAVY_SLOTS"] = "x"
            self.assertEqual(queues.slots("heavy", host_with("queue heavy slots=0\n")), 1)

    def test_each_check_gets_its_share_of_the_cores(self) -> None:
        with mock.patch("os.cpu_count", return_value=16):
            self.assertEqual(queues.cpus_per_heavy_slot(host_with("")), 8)
            self.assertEqual(queues.cpus_per_heavy_slot(host_with("queue heavy slots=3\n")), 5)

    def test_no_host_config_or_an_unreadable_one_falls_back_to_the_cores(self) -> None:
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        os.environ["KIT_HOST_CONFIG"] = os.path.join(folder, "missing")
        with mock.patch("os.cpu_count", return_value=16):
            self.assertEqual((queues.slots("heavy"), queues.slots("standard")), (2, 4))
            locked = os.path.join(folder, "host")
            with open(locked, "w") as handle:
                handle.write("queue heavy slots=3\n")
            os.environ["KIT_HOST_CONFIG"] = locked
            with mock.patch("builtins.open", side_effect=PermissionError("not this user's")):
                self.assertEqual(queues.slots("heavy"), 2)
            self.assertEqual(queues.slots("heavy"), 3)

    def test_kit_cpus_reaches_the_check(self) -> None:
        os.environ["KIT_QUEUE_HEAVY_SLOTS"] = "2"
        with mock.patch("os.cpu_count", return_value=16):
            self.assertEqual(runas.SameUser().env()["KIT_CPUS"], "8")
            self.assertIn("KIT_CPUS=8", runas.OtherUser("kit-runner").command("true"))

    def test_dashboard_says_how_many_at_a_time(self) -> None:
        self.assertIn("2 at a time", dashboard.queue_blurb("heavy", 2))
        self.assertIn("one at a time", dashboard.queue_blurb("heavy", 1))
        self.assertIn("4 at a time", dashboard.queue_blurb("standard", 4))
        self.assertIn("2 at a time", dashboard.queue_body("heavy", {"slots": 2, "holders": [], "waiters": []}))

    def test_heavy_holds_as_many_jobs_as_slots(self) -> None:
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        os.environ.update(KIT_QUEUE_DIR=folder, KIT_QUEUE_HEAVY_SLOTS="2")
        first, second = queues.Ticket("heavy", "a"), queues.Ticket("heavy", "b")
        first.acquire()
        second.acquire()
        self.addCleanup(first.release)
        self.addCleanup(second.release)
        self.assertEqual(sorted([first.meta["slot"], second.meta["slot"]]), ["heavy", "heavy-1"])
        third = queues.open_lock(folder, "heavy")
        self.addCleanup(third.close)
        self.assertFalse(queues._try_lock(third))


class ParallelPollTest(unittest.TestCase):
    def test_two_slots_check_two_prs_at_once_and_each_once(self) -> None:
        spans, polls, sb = two_prs_polled(2)
        self.addCleanup(sb.cleanup)
        self.assertEqual(set(spans), {"first", "second"})
        self.assertTrue(overlapped(spans), spans)
        self.assertEqual(polls[0]["at_once"], 2)
        self.assertEqual(sorted(c["pr"] for c in polls[0]["checked"]), sorted(p["pr"] for p in polls[0]["prs"]))
        self.assertEqual(len(polls[0]["checked"]), 2)
        self.assertEqual(polls[1]["checked"], [])

    def test_two_prs_passing_at_once_merge_one_and_recheck_the_other(self) -> None:
        spans, polls, sb = two_prs_polled(2, approve=True)
        self.addCleanup(sb.cleanup)
        self.assertTrue(overlapped(spans), spans)
        first, second = polls
        self.assertEqual(len(first["merged"]), 1, first)
        self.assertEqual([w["pr"] for w in first["waiting"]], [n for n in (1, 2) if n not in first["merged"]], first)
        self.assertIn("main moved", first["waiting"][0]["why"])
        self.assertEqual([c["pr"] for c in second["checked"]], [w["pr"] for w in first["waiting"]], second)

    def test_a_pr_held_by_another_run_is_left_alone(self) -> None:
        import fcntl
        sb = Sandbox()
        self.addCleanup(sb.cleanup)
        sb.branch("held")
        sb.commit({"app/held.py": "X = 1\n"}, "Add a file")
        number = sb.open_pr("Add a file")
        state = os.path.join(sb.dir, "hosts", "wsl-a", "state", "org_app")
        os.makedirs(state)
        with open(os.path.join(state, "pr-%d.lock" % number), "a+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            out = sb.kit_run(["runner", "poll", "--repo", "org/app", "--pr", str(number), "--judged"], sb.dir, "kit-gatekeeper[bot]")
        summary = json.loads([line for line in out.stdout.splitlines() if line.startswith("{")][-1])
        self.assertEqual(summary["checked"], [])
        self.assertNotIn("prs", summary)


class GitLockTest(unittest.TestCase):
    PROBE = "import fcntl, sys\nwith open(sys.argv[1], 'a') as handle:\n    try:\n        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)\n        print('got it')\n    except OSError:\n        print('held')\n"

    def test_git_lock_keeps_other_processes_out_and_nests_in_one(self) -> None:
        state = tempfile.mkdtemp(prefix="kit-git-lock-")
        self.addCleanup(shutil.rmtree, state, True)
        ws = runner.Workspace.__new__(runner.Workspace)
        ws.git_depth = 0
        ws.state_path = lambda name: os.path.join(state, name)
        path = ws.state_path("git.lock")

        def probe() -> str:
            return subprocess.run([sys.executable, "-c", self.PROBE, path], capture_output=True, text=True, check=True).stdout.strip()

        with ws.git_lock():
            with ws.git_lock():
                self.assertEqual(probe(), "held")
            self.assertEqual(probe(), "held", "the outer hold stays after the nested one ends")
        self.assertEqual(probe(), "got it")


class ChildFailureTest(unittest.TestCase):
    def test_a_crashed_pr_check_is_an_error_and_the_poll_exits_nonzero(self) -> None:
        crash = [sys.executable, "-c", "import sys; print('checking'); print('{not json'); sys.exit(3)"]
        with mock.patch.object(runner, "kit_argv", return_value=(crash, dict(os.environ))):
            found = runner.check_prs_at_once("org/app", [7], True, 1)
        self.assertEqual(found, [{"error": "the check of PR #7 exited with 3"}])
        self.assertEqual(runner.last_json_line('{"a": 1}\n{broken\n'), {"a": 1})
        args = mock.Mock(pr=None, all=False, repo="org/app", judged=True, no_merge=False)
        for summary, code in (({"repo": "org/app", "errors": ["the check of PR #7 exited with 3"]}, 1), ({"repo": "org/app"}, 0)):
            with mock.patch.object(runner, "poll", return_value=summary), mock.patch("sys.stdout"):
                self.assertEqual(commands.cmd_runner_poll(args), code)


class PollAllHandOverTest(unittest.TestCase):
    def test_poll_all_polls_every_repo_after_handing_over(self) -> None:
        sb = Sandbox()
        self.addCleanup(sb.cleanup)
        with open(sb.hosts["wsl-a"], "a") as handle:
            handle.write("repo org/app target=main\n")
        out = sb.kit_run(["runner", "poll", "--all"], sb.dir, "kit-gatekeeper[bot]", kit=pyz("release-other"))
        summaries = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{") and '"judge"' in line]
        self.assertEqual(len(summaries), 2, out.stdout)
        self.assertTrue(all(s["kit_version"] == "release-1" and s["judge"].endswith(".pyz") for s in summaries), summaries)


FAKE_TESTS = '''import time
import unittest


class T(unittest.TestCase):
    def test_good(self):
        time.sleep(0.2)

    def test_bad(self):
        self.assertEqual(1, 2, "planted failure")

    def test_broken(self):
        raise RuntimeError("planted error")
'''


class RunTestsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        with open(os.path.join(self.folder, "test_fake.py"), "w") as handle:
            handle.write(FAKE_TESTS)
        self.times = os.path.join(self.folder, "times.json")

    def run_tests(self, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, os.path.join(HERE, "run_tests.py"), "--folder", self.folder, "--times-file", self.times]
                              + list(extra), capture_output=True, text=True, timeout=120)

    def test_failures_and_errors_are_reported_and_exit_nonzero(self) -> None:
        proc = self.run_tests("--workers", "2")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("FAIL: test_fake.T.test_bad", proc.stdout)
        self.assertIn("planted failure", proc.stdout)
        self.assertIn("ERROR: test_fake.T.test_broken", proc.stdout)
        self.assertIn("Ran 3 tests in", proc.stdout)
        self.assertIn("with 2 workers: FAILED (failures=1, errors=1, skipped=0)", proc.stdout)
        with open(self.times) as handle:
            self.assertGreater(json.load(handle)["test_fake.T.test_good"], 0.1)

    def test_a_module_that_fails_to_import_shows_its_import_error(self) -> None:
        with open(os.path.join(self.folder, "test_broken_import.py"), "w") as handle:
            handle.write("import no_such_module_here\n")
        proc = self.run_tests("--workers", "2")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("ERROR: unittest.loader._FailedTest.test_broken_import", proc.stdout)
        self.assertIn("No module named 'no_such_module_here'", proc.stdout)

    def test_passing_tests_exit_zero_with_kit_cpus_workers(self) -> None:
        proc = subprocess.run([sys.executable, os.path.join(HERE, "run_tests.py"), "--folder", self.folder, "--times-file", self.times,
                               "test_good"], capture_output=True, text=True, timeout=120, env=dict(os.environ, KIT_CPUS="3"))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("Ran 1 tests in", proc.stdout)
        self.assertIn("with 3 workers: OK", proc.stdout)

    def test_longest_first_with_new_tests_before_known_ones(self) -> None:
        sys.path.insert(0, HERE)
        self.addCleanup(sys.path.remove, HERE)
        import run_tests
        order = run_tests.longest_first(["a", "b", "c", "new"], {"a": 1.0, "b": 9.0, "c": 4.0})
        self.assertEqual(order, ["new", "b", "c", "a"])


def build_in_child(version: str) -> None:
    import harness
    harness._BUILT.clear()
    harness.pyz(version)


class ForkedWorkersBuildTest(unittest.TestCase):
    def test_workers_forked_after_the_build_folder_is_made_each_build_their_own_kit(self) -> None:
        import multiprocessing
        context = multiprocessing.get_context("fork")
        children = [context.Process(target=build_in_child, args=("fork-race",)) for _ in range(6)]
        for child in children:
            child.start()
        for child in children:
            child.join(60)
        stuck = [child for child in children if child.is_alive()]
        for child in stuck:
            child.kill()
        self.assertEqual(stuck, [], "a build took over 60 seconds")
        self.assertEqual([child.exitcode for child in children], [0] * 6)


if __name__ == "__main__":
    unittest.main()
