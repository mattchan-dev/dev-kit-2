"""The regular Gatekeeper poll checks advisory reviewer readiness even without a PR."""
import json
import subprocess
import tempfile
import time
import unittest
import types
from pathlib import Path
from unittest import mock

from harness import SandboxTest, git
from kit import dashboard, review, runner
from kit.settings import Row, load_text


class ReadinessTest(SandboxTest):
    def setUp(self):
        self.fixture = tempfile.TemporaryDirectory(prefix="kit-readiness-")
        self.addCleanup(self.fixture.cleanup)
        root = Path(self.fixture.name)
        self.version = root / "version"
        self.calls = root / "calls"
        self.fail = root / "fail"
        self.version.write_text("1.0")
        self.calls.write_text("")
        script = root / "tool.sh"
        script.write_text('cat >/dev/null\nprintf x >> "%s"\n[ -f "%s" ] && exit 7\nprintf \'{"session_id":"fresh","result":"OK"}\\n\'\n'
                          % (self.calls, self.fail))
        self.extra_settings = ('reviewer codex run="sh %s" session=json:session_id version="cat %s" trusted=no\n'
                               'reviewer trusted run="sh %s" session=json:session_id version="cat %s" trusted=yes\n'
                               % (script, self.version, script, self.version))
        super().setUp()

    def test_regular_poll_without_prs_reuses_probe_and_reports_failures(self):
        first = self.sb.poll()
        self.assertEqual(first["checked"], [])
        self.assertEqual(len(first["reviewer_readiness"]), 1)
        self.assertTrue(first["reviewer_readiness"][0]["ok"])
        self.assertEqual(first["reviewer_readiness"][0]["tool"], "codex")
        self.assertEqual(self.calls.read_text(), "x")
        self.assertEqual(self.sb.poll()["reviewer_readiness"], first["reviewer_readiness"])
        self.assertEqual(self.calls.read_text(), "x")
        self.version.write_text("2.0")
        self.fail.touch()
        failed = self.sb.poll()["reviewer_readiness"]
        self.assertFalse(failed[0]["ok"])
        self.assertIn("the tool exited with 7", failed[0]["problems"])
        self.assertEqual(self.calls.read_text(), "xx")
        self.assertEqual(self.sb.poll()["reviewer_readiness"], failed)
        self.assertEqual(self.calls.read_text(), "xx")
        html = dashboard.repo_section({"repo": "org/app", "last_poll": {"reviewer_readiness": failed}})
        self.assertIn("codex 2.0: FAIL (advisory readiness)", html)
        self.fail.unlink()
        self.sb.kit_run(["peer-review", "--test", "codex", "--repo", "org/app"], self.sb.dir, "kit-gatekeeper[bot]")
        self.assertTrue(self.sb.poll()["reviewer_readiness"][0]["ok"])
        self.assertEqual(self.calls.read_text(), "xxx")

    def test_readiness_lock_failure_does_not_stop_normal_pr_checks(self):
        self.sb.poll()
        row = review.reviewers(load_text(self.extra_settings))[0]
        state = Path(next(iter(self.sb.hosts.values()))).parent / "state"
        lock = state / (review.advisory_key(row).replace(":", "-") + ".lock")
        lock.unlink()
        lock.mkdir()
        self.sb.branch("normal-pr")
        self.sb.commit({"app/util.py": "answer = 42\n"}, "Add normal helper")
        number = self.sb.open_pr("Add normal helper")
        result = self.sb.poll()
        self.assertFalse(result["reviewer_readiness"][0]["ok"])
        self.assertIn("readiness check could not finish", result["reviewer_readiness"][0]["problems"][0])
        self.assertEqual(result["checked"], [{"pr": number, "ok": True}])
        published = json.loads(git(["show", "refs/kit/status:status.json"], self.sb.base))
        self.assertEqual(result["reviewer_readiness"], published["last_poll"]["reviewer_readiness"])

    def test_broken_write_lock_prevents_connection_probes_on_repeated_polls(self):
        state = Path(next(iter(self.sb.hosts.values()))).parent / "state"
        state.mkdir(parents=True, exist_ok=True)
        lock = Path(review.tested_path(str(state)) + ".lock")
        lock.mkdir()
        for _ in range(2):
            result = self.sb.poll()
            self.assertFalse(result["reviewer_readiness"][0]["ok"])
            self.assertEqual(self.calls.read_text(), "")
            published = json.loads(git(["show", "refs/kit/status:status.json"], self.sb.base))
            self.assertEqual(result["reviewer_readiness"], published["last_poll"]["reviewer_readiness"])
        self.sb.branch("normal-pr")
        self.sb.commit({"app/util.py": "answer = 42\n"}, "Add normal helper")
        number = self.sb.open_pr("Add normal helper")
        result = self.sb.poll()
        self.assertEqual(result["checked"], [{"pr": number, "ok": True}])
        self.assertFalse(result["reviewer_readiness"][0]["ok"])

    def test_malformed_cache_records_are_recovered_without_stopping_pr_checks(self):
        self.sb.poll()
        row = review.reviewers(load_text(self.extra_settings))[0]
        state = Path(next(iter(self.sb.hosts.values()))).parent / "state"
        path = Path(review.tested_path(str(state)))
        path.write_text(json.dumps({"codex": ["not a record"], review.advisory_key(row):
                                    {"ok": True, "command": review.command_hash(row), "version": "1.0",
                                     "at": "bad timestamp", "problems": "bad problems"}}))
        self.sb.branch("normal-pr")
        self.sb.commit({"app/util.py": "answer = 42\n"}, "Add normal helper")
        number = self.sb.open_pr("Add normal helper")
        result = self.sb.poll()
        self.assertTrue(result["reviewer_readiness"][0]["ok"])
        self.assertEqual(result["checked"], [{"pr": number, "ok": True}])
        published = json.loads(git(["show", "refs/kit/status:status.json"], self.sb.base))
        self.assertEqual(result["reviewer_readiness"], published["last_poll"]["reviewer_readiness"])
        self.assertNotIn("codex", review.load_tested(str(state)))

    def test_deeply_nested_cache_is_recovered_without_stopping_pr_checks(self):
        self.sb.poll()
        state = Path(next(iter(self.sb.hosts.values()))).parent / "state"
        path = Path(review.tested_path(str(state)))
        path.write_text("[" * 10000 + "0" + "]" * 10000)
        self.sb.branch("normal-pr")
        self.sb.commit({"app/util.py": "answer = 42\n"}, "Add normal helper")
        number = self.sb.open_pr("Add normal helper")
        result = self.sb.poll()
        self.assertTrue(result["reviewer_readiness"][0]["ok"])
        self.assertEqual(result["checked"], [{"pr": number, "ok": True}])
        published = json.loads(git(["show", "refs/kit/status:status.json"], self.sb.base))
        self.assertEqual(result["reviewer_readiness"], published["last_poll"]["reviewer_readiness"])

    def test_version_rollback_rechecks_current_install_once(self):
        self.fail.touch()
        manual = self.sb.kit_run(["peer-review", "--test", "codex", "--repo", "org/app"],
                                 self.sb.dir, "kit-gatekeeper[bot]", check=False)
        self.assertNotEqual(manual.returncode, 0)
        self.assertFalse(self.sb.poll()["reviewer_readiness"][0]["ok"])
        self.assertEqual(self.calls.read_text(), "x")
        self.version.write_text("2.0")
        self.fail.unlink()
        self.assertTrue(self.sb.poll()["reviewer_readiness"][0]["ok"])
        self.assertEqual(self.calls.read_text(), "xx")
        self.version.write_text("1.0")
        rollback = self.sb.poll()["reviewer_readiness"]
        self.assertTrue(rollback[0]["ok"])
        self.assertEqual(self.calls.read_text(), "xxx")
        self.assertEqual(self.sb.poll()["reviewer_readiness"], rollback)
        self.assertEqual(self.calls.read_text(), "xxx")


class CacheTest(unittest.TestCase):
    def test_auto_readiness_is_not_a_trusted_certificate_and_never_crosses_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            def row(command, trust="no"):
                return Row("reviewer", ["codex"], {"run": command, "version": "version", "trusted": trust}, 1, "kit-settings")

            calls = []
            def run(command, prompt, cwd, timeout):
                if command == "version":
                    return 0, "1.0"
                calls.append(command)
                return 0, '{"session_id":"s","result":"OK"}'

            first = row("one")
            other = row("two")
            for candidate in (first, other, first, other):
                self.assertTrue(review.check_advisory(candidate, run, folder, folder)["ok"])
            self.assertEqual(calls, ["one", "two"])
            records = review.load_tested(folder)
            self.assertTrue(review.tested_tool(first, records, "1.0")[0])
            self.assertFalse(review.is_trusted(row("one", "yes"), records, "1.0")[0])
            self.assertFalse(review.tested_tool(row("three"), records, "1.0")[0])
            self.assertFalse(review.tested_tool(first, records, "2.0")[0])
            self.assertFalse(review.is_trusted(row("one", "yes"), {"codex": records[review.advisory_key(first)]}, "1.0")[0])
            manual = review.test_tool(first, run, folder)
            manual["version"] = "0.9"
            manual["at"] = records[review.advisory_key(first)]["at"] - 1
            review.save_tested(folder, "codex", manual)
            ws = types.SimpleNamespace(host=types.SimpleNamespace(state_dir=lambda: folder))
            self.assertIn("it passed", runner.retest_if_new_version(ws, first, run, folder, review.load_tested(folder)))
            self.assertEqual(runner.retest_if_new_version(ws, first, run, folder, review.load_tested(folder)), "")
            self.assertEqual(calls, ["one", "two", "one", "one"])


    def test_manual_success_and_failure_survive_retries_of_another_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            def row(command):
                return Row("reviewer", ["codex"], {"run": command, "version": "version", "trusted": "no"}, 1, "kit-settings")

            failing = {"a"}
            calls = []
            def run(command, prompt, cwd, timeout):
                if command == "version":
                    return 0, "1.0"
                calls.append(command)
                return (7, "") if command in failing else (0, '{"session_id":"s","result":"OK"}')

            a, b = row("a"), row("b")
            self.assertFalse(review.check_advisory(a, run, folder, folder)["ok"])
            self.assertTrue(review.check_advisory(b, run, folder, folder)["ok"])
            failing.clear()
            review.save_tested(folder, a.name, review.test_tool(a, run, folder), row=a)
            failing.add("b")
            review.save_tested(folder, b.name, review.test_tool(b, run, folder), row=b)
            self.assertTrue(review.check_advisory(a, run, folder, folder)["ok"])
            self.assertFalse(review.check_advisory(b, run, folder, folder)["ok"])
            failing.clear()
            review.save_tested(folder, a.name, review.test_tool(a, run, folder), row=a)
            self.assertFalse(review.check_advisory(b, run, folder, folder)["ok"])
            self.assertFalse(review.tested_tool(b, review.load_tested(folder), "1.0")[0])
            self.assertEqual(calls, ["a", "b", "a", "b", "a"])

    def test_timeout_preserves_version_and_invalidates_earlier_advisory_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            row = Row("reviewer", ["codex"], {"run": "codex", "version": "version", "trusted": "no"}, 1, "kit-settings")
            def ready(command, prompt, cwd, timeout):
                return (0, "1.0") if command == "version" else (0, '{"session_id":"s","result":"OK"}')
            def timed_out(command, prompt, cwd, timeout):
                if command == "version":
                    return 0, "1.0"
                raise subprocess.TimeoutExpired(command, timeout)
            self.assertTrue(review.check_advisory(row, ready, folder, folder)["ok"])
            result = review.test_tool(row, timed_out, folder)
            self.assertEqual(result["version"], "1.0")
            self.assertFalse(result["ok"])
            review.save_tested(folder, row.name, result, row=row)
            self.assertFalse(review.check_advisory(row, ready, folder, folder)["ok"])
            self.assertFalse(review.tested_tool(row, review.load_tested(folder), "1.0")[0])


    def test_pre_upgrade_manual_certificate_survives_testing_another_command(self):
        with tempfile.TemporaryDirectory() as folder:
            def row(command, trusted):
                return Row("reviewer", ["codex"], {"run": command, "version": "version", "trusted": trusted}, 1, "kit-settings")
            def run(command, prompt, cwd, timeout):
                return (0, "1.0") if command == "version" else (0, '{"session_id":"s","result":"OK"}')
            a, b = row("old-command", "yes"), row("new-command", "no")
            review.save_tested(folder, a.name, review.test_tool(a, run, folder))
            self.assertTrue(review.is_trusted(a, review.load_tested(folder), "1.0")[0])
            review.save_tested(folder, b.name, review.test_tool(b, run, folder), row=b)
            records = review.load_tested(folder)
            self.assertTrue(review.is_trusted(a, records, "1.0")[0])
            self.assertTrue(review.tested_tool(b, records, "1.0")[0])
            self.assertFalse(review.is_trusted(row("other-command", "yes"), records, "1.0")[0])
            self.assertFalse(review.is_trusted(a, records, "2.0")[0])

    def test_malformed_cache_shape_and_field_types_are_not_certificates(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(review.tested_path(folder))
            valid = {"ok": True, "command": "hash", "version": "1.0", "session": "s", "at": 1.0, "problems": []}
            path.write_text("[]")
            self.assertEqual(review.load_tested(folder), {})
            broken = {"list": ["not a record"], "no-version": {"ok": True, "command": "hash"},
                      "not-bool": dict(valid, ok="true"), "no-session": dict(valid, session=""),
                      "bad-time": dict(valid, at="yesterday"),
                      "bad-problems": dict(valid, problems=[{}]), "nan": dict(valid, at=float("nan")),
                      "flag": dict(valid, automatic_advisory="no"), "valid": valid}
            path.write_text(json.dumps(broken))
            self.assertEqual(review.load_tested(folder), {"valid": valid})


    def test_unreadable_cache_does_not_erase_certificates_or_start_probe(self):
        with tempfile.TemporaryDirectory() as folder:
            row = Row("reviewer", ["codex"], {"run": "codex", "version": "version", "trusted": "no"}, 1, "kit-settings")
            trusted = Row("reviewer", ["other"], {"run": "other", "version": "version", "trusted": "yes"}, 1, "kit-settings")
            calls = []
            def run(command, prompt, cwd, timeout):
                if command == "version":
                    return 0, "1.0"
                calls.append(command)
                return 0, '{"session_id":"s","result":"OK"}'
            review.save_tested(folder, trusted.name, review.test_tool(trusted, run, folder), row=trusted)
            path = Path(review.tested_path(folder))
            before = path.read_bytes()
            real_open = open
            def denied(file, mode="r", *args, **kwargs):
                if str(file) == str(path) and mode == "r":
                    raise PermissionError("cache read denied")
                return real_open(file, mode, *args, **kwargs)
            with mock.patch("builtins.open", side_effect=denied):
                for _ in range(2):
                    with self.assertRaises(PermissionError):
                        review.check_advisory(row, run, folder, folder)
                self.assertFalse(review.is_trusted(trusted, review.load_tested(folder), "1.0")[0])
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(calls, ["other"])
            self.assertTrue(review.is_trusted(trusted, review.load_tested(folder), "1.0")[0])

    def test_clock_rollback_preserves_new_probe_and_manual_retry_order(self):
        with tempfile.TemporaryDirectory() as folder:
            row = Row("reviewer", ["codex"], {"run": "codex", "version": "version", "trusted": "no"}, 1, "kit-settings")
            calls, version, failed = [], ["1.0"], [False]
            def run(command, prompt, cwd, timeout):
                if command == "version":
                    return 0, version[0]
                calls.append(command)
                return (7, "") if failed[0] else (0, '{"session_id":"s","result":"OK"}')
            manual = review.test_tool(row, run, folder)
            manual["at"] += 3600
            review.save_tested(folder, row.name, manual, row=row)
            version[0], failed[0] = "2.0", True
            for _ in range(2):
                self.assertFalse(review.check_advisory(row, run, folder, folder)["ok"])
            self.assertEqual(calls, ["codex", "codex"])
            failed[0] = False
            review.save_tested(folder, row.name, review.test_tool(row, run, folder), row=row)
            self.assertTrue(review.check_advisory(row, run, folder, folder)["ok"])
            self.assertEqual(calls, ["codex"] * 3)
            version[0] = "1.0"
            self.assertTrue(review.check_advisory(row, run, folder, folder)["ok"])
            self.assertTrue(review.check_advisory(row, run, folder, folder)["ok"])
            self.assertEqual(calls, ["codex"] * 4)

    def test_failed_result_write_reservation_prevents_second_probe(self):
        with tempfile.TemporaryDirectory() as folder:
            row = Row("reviewer", ["codex"], {"run": "codex", "version": "version", "trusted": "no"}, 1, "kit-settings")
            calls = []
            def run(command, prompt, cwd, timeout):
                if command == "version":
                    return 0, "1.0"
                calls.append(command)
                return 0, '{"session_id":"s","result":"OK"}'
            real_write = review.write_tested
            writes = []
            def fail_final_write(state, data):
                writes.append(data)
                if len(writes) == 2:
                    raise OSError("result write failed")
                return real_write(state, data)
            with mock.patch.object(review, "write_tested", side_effect=fail_final_write):
                with self.assertRaises(OSError):
                    review.check_advisory(row, run, folder, folder)
            self.assertEqual(calls, ["codex"])
            failure = review.check_advisory(row, run, folder, folder)
            self.assertFalse(failure["ok"])
            self.assertIn("could not be saved", failure["problems"][0])
            self.assertEqual(calls, ["codex"])
            review.save_tested(folder, row.name, review.test_tool(row, run, folder), row=row)
            self.assertTrue(review.check_advisory(row, run, folder, folder)["ok"])
            self.assertEqual(calls, ["codex", "codex"])

    def test_manual_retry_during_advisory_probe_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            row = Row("reviewer", ["codex"], {"run": "codex", "version": "version", "trusted": "no"}, 1, "kit-settings")
            def run(command, prompt, cwd, timeout):
                if command == "version":
                    return 0, "1.0"
                record = dict(review.load_tested(folder)[review.advisory_key(row)], automatic_advisory=False,
                              at=time.time(), problems=["explicit manual retry failed"])
                review.save_tested(folder, row.name, record, row=row)
                return 0, '{"session_id":"s","result":"OK"}'
            result = review.check_advisory(row, run, folder, folder)
            self.assertFalse(result["ok"])
            self.assertEqual(result["problems"], ["explicit manual retry failed"])
            self.assertFalse(review.tested_tool(row, review.load_tested(folder), "1.0")[0])


    def test_older_kit_manual_failure_invalidates_newer_kit_certificate(self):
        with tempfile.TemporaryDirectory() as folder:
            def row(command, trust):
                return Row("reviewer", ["codex"], {"run": command, "version": "version", "trusted": trust}, 1, "kit-settings")
            calls, failed = [], [False]
            def run(command, prompt, cwd, timeout):
                if command == "version":
                    return 0, "1.0"
                calls.append(command)
                return (7, "") if failed[0] else (0, '{"session_id":"s","result":"OK"}')
            trusted = row("one", "yes")
            advisory = row("one", "no")
            review.save_tested(folder, trusted.name, review.test_tool(trusted, run, folder), row=trusted)
            self.assertTrue(review.is_trusted(trusted, review.load_tested(folder), "1.0")[0])
            failed[0] = True
            legacy = review.test_tool(trusted, run, folder)
            legacy["at"] -= 3600
            path = Path(review.tested_path(folder))
            data = json.loads(path.read_text())
            data[trusted.name] = legacy
            path.write_text(json.dumps(data))
            self.assertFalse(review.is_trusted(trusted, review.load_tested(folder), "1.0")[0])
            self.assertFalse(review.check_advisory(advisory, run, folder, folder)["ok"])
            self.assertEqual(calls, ["one", "one"])
            failed[0] = False
            other = row("two", "no")
            review.save_tested(folder, other.name, review.test_tool(other, run, folder), row=other)
            self.assertFalse(review.is_trusted(trusted, review.load_tested(folder), "1.0")[0])
            self.assertFalse(review.check_advisory(advisory, run, folder, folder)["ok"])
            review.save_tested(folder, trusted.name, review.test_tool(trusted, run, folder), row=trusted)
            self.assertTrue(review.is_trusted(trusted, review.load_tested(folder), "1.0")[0])
            self.assertTrue(review.check_advisory(advisory, run, folder, folder)["ok"])
            self.assertEqual(calls, ["one", "one", "two", "one"])

    def test_older_kit_name_slot_overwrites_invalidate_prior_same_name_certificates(self):
        with tempfile.TemporaryDirectory() as folder:
            def row(name, command, trust="yes"):
                return Row("reviewer", [name], {"run": command, "version": "version", "trusted": trust}, 1, "kit-settings")
            calls, failed = [], set()
            def run(command, prompt, cwd, timeout):
                if command == "version":
                    return 0, "1.0"
                calls.append(command)
                return (7, "") if command in failed else (0, '{"session_id":"s","result":"OK"}')
            a, b, c = row("codex", "a"), row("codex", "b"), row("other", "c")
            for candidate in (a, b, c):
                review.save_tested(folder, candidate.name, review.test_tool(candidate, run, folder), row=candidate)
            failed.add("a")
            path = Path(review.tested_path(folder))
            for candidate in (a, b):
                data = json.loads(path.read_text())
                data[candidate.name] = review.test_tool(candidate, run, folder)
                path.write_text(json.dumps(data))
            self.assertFalse(review.is_trusted(a, review.load_tested(folder), "1.0")[0])
            self.assertTrue(review.is_trusted(b, review.load_tested(folder), "1.0")[0])
            self.assertTrue(review.is_trusted(c, review.load_tested(folder), "1.0")[0])
            advisory = row("codex", "a", "no")
            failed.clear()
            self.assertTrue(review.check_advisory(advisory, run, folder, folder)["ok"])
            self.assertTrue(review.check_advisory(advisory, run, folder, folder)["ok"])
            self.assertFalse(review.is_trusted(a, review.load_tested(folder), "1.0")[0])
            review.save_tested(folder, b.name, review.test_tool(b, run, folder), row=b)
            self.assertFalse(review.is_trusted(a, review.load_tested(folder), "1.0")[0])
            review.save_tested(folder, a.name, review.test_tool(a, run, folder), row=a)
            for candidate in (a, b, c):
                self.assertTrue(review.is_trusted(candidate, review.load_tested(folder), "1.0")[0])
            self.assertEqual(calls, ["a", "b", "c", "a", "b", "a", "b", "a"])

    def test_version_change_during_probe_reports_reserved_version(self):
        with tempfile.TemporaryDirectory() as folder:
            row = Row("reviewer", ["codex"], {"run": "codex", "version": "version", "trusted": "no"}, 1, "kit-settings")
            calls, versions = [], iter(["1.0", "2.0", "2.0", "2.0", "2.0"])
            def run(command, prompt, cwd, timeout):
                if command == "version":
                    return 0, next(versions)
                calls.append(command)
                return 0, '{"session_id":"s","result":"OK"}'
            first = review.check_advisory(row, run, folder, folder)
            self.assertFalse(first["ok"])
            self.assertEqual(first["version"], "1.0")
            self.assertIn("2.0", " ".join(first["problems"]))
            self.assertTrue(review.check_advisory(row, run, folder, folder)["ok"])
            self.assertTrue(review.check_advisory(row, run, folder, folder)["ok"])
            self.assertEqual(calls, ["codex", "codex"])

    def test_manual_retry_for_new_version_supersedes_in_flight_probe(self):
        with tempfile.TemporaryDirectory() as folder:
            row = Row("reviewer", ["codex"], {"run": "codex", "version": "version", "trusted": "no"}, 1, "kit-settings")
            calls, version = [], ["1.0"]
            def run(command, prompt, cwd, timeout):
                if command == "version":
                    return 0, version[0]
                calls.append(command)
                version[0] = "2.0"
                def failed(command, prompt, cwd, timeout):
                    if command == "version":
                        return 0, version[0]
                    calls.append(command)
                    return 7, ""
                review.save_tested(folder, row.name, review.test_tool(row, failed, folder), row=row)
                return 0, '{"session_id":"s","result":"OK"}'
            self.assertFalse(review.check_advisory(row, run, folder, folder)["ok"])
            self.assertFalse(review.check_advisory(row, run, folder, folder)["ok"])
            self.assertEqual(calls, ["codex", "codex"])

    def test_advisory_version_retest_respects_write_lock(self):
        with tempfile.TemporaryDirectory() as folder:
            row = Row("reviewer", ["codex"], {"run": "codex", "version": "version", "trusted": "no"}, 1, "kit-settings")
            calls = []
            version = ["1.0"]
            def run(command, prompt, cwd, timeout):
                if command == "version":
                    return 0, version[0]
                calls.append(command)
                return 0, '{"session_id":"s","result":"OK"}'
            review.save_tested(folder, row.name, review.test_tool(row, run, folder), row=row)
            lock = Path(review.tested_path(folder) + ".lock")
            lock.unlink()
            lock.mkdir()
            version[0] = "2.0"
            ws = types.SimpleNamespace(host=types.SimpleNamespace(state_dir=lambda: folder))
            for _ in range(2):
                note = runner.retest_if_new_version(ws, row, run, folder, review.load_tested(folder))
                self.assertIn("readiness could not finish", note)
            self.assertEqual(calls, ["codex"])
