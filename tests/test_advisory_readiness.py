"""The regular Gatekeeper poll checks advisory reviewer readiness even without a PR."""
import tempfile
import unittest
import types
from pathlib import Path

from harness import SandboxTest
from kit import dashboard, review, runner
from kit.settings import Row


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
            review.save_tested(folder, "codex", manual)
            ws = types.SimpleNamespace(host=types.SimpleNamespace(state_dir=lambda: folder))
            self.assertEqual(runner.retest_if_new_version(ws, first, run, folder, review.load_tested(folder)), "")
            self.assertEqual(calls, ["one", "two", "one"])
