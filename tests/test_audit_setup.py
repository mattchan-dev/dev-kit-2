import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import harness
from kit import appaccess, audit, cli, errors, github, host, hostsetup, releasehost


class AuditTest(unittest.TestCase):
    def setUp(self):
        self.app = dict(id=3, app_id=7, app_slug="editor", repository_selection="all", permissions={"contents": "write"})
        self.rules = [dict(type=kind, ruleset_id=2, ruleset_source="org", ruleset_source_type="Organization")
                      for kind in ("pull_request", "update")]
        self.detail = dict(id=2, source="org", source_type="Organization", enforcement="active", target="branch",
                           rules=self.rules, bypass_actors=[dict(actor_type="Integration", actor_id=8, bypass_mode="always")])
        self.responses = {
            "/orgs/org/installations": dict(total_count=1, installations=[self.app]),
            "/user/installations/3/repositories": dict(total_count=1, repositories=[dict(full_name="org/app")]),
            "/repos/org/app/branches/main": {"protected": True},
            "/repos/org/app/branches/main/protection": appaccess.NotFound("HTTP 404"),
            "/repos/org/app/rules/branches/main": self.rules,
            "/repos/org/app/rulesets/2": self.detail,
        }

    def read(self, method, path):
        self.assertEqual(method, "GET")
        value = self.responses.get(path.split("?")[0], [])
        if isinstance(value, Exception):
            raise value
        return value

    def check_access(self, ok, reason):
        gh = github.RealGitHub(None, "gate")
        gh._call = self.read
        with patch.object(audit, "host_credentials", return_value=[]):
            report = audit.run(["org/app"], Mock(role_login=Mock(return_value="gate")), None, gh)
        text = audit.render(report)
        self.assertEqual(report["ok"], ok, text)
        self.assertIn(reason, text)

    def test_restricted_writer_and_selected_scope(self):
        self.check_access(True, "branch writer")
        self.app["repository_selection"] = "selected"
        self.check_access(True, "branch only")
        self.responses["/user/installations/3/repositories"]["repositories"][0]["full_name"] = "org/other"
        self.check_access(False, "unverified")

    def test_bypass_modes_and_hidden_actors(self):
        for mode in ("always", "exempt", "pull_request"):
            self.detail["bypass_actors"] = [dict(actor_type="Integration", actor_id=7, bypass_mode=mode)]
            self.check_access(False, "main bypass: " + mode)
        del self.detail["bypass_actors"]
        self.check_access(False, "unverified")

    def test_unprotected_or_inconclusive(self):
        self.detail["enforcement"] = "evaluate"
        self.check_access(False, "inconsistent")
        self.responses["/repos/org/app/branches/main"] = {"protected": False}
        self.check_access(False, "direct write")
        for key in ("/repos/org/app/branches/main", "/orgs/org/installations"):
            self.responses[key] = errors.KitError("HTTP 403")
            self.check_access(False, "unverified")
        self.responses["/orgs/org/installations"] = dict(total_count=2, installations=[self.app])
        self.check_access(False, "incomplete installations")

    def test_admin_or_incomplete_access_stays_flagged(self):
        self.app["permissions"]["administration"] = "write"
        self.check_access(False, "can change protection")
        self.app["permissions"] = {}
        self.check_access(False, "incomplete installation")
        self.app["permissions"] = {"contents": "write"}
        self.responses["/repos/org/app/branches/main/protection"] = errors.KitError("HTTP 403")
        self.check_access(False, "unverified")

    def test_classic_restrictions(self):
        self.rules.clear()
        apps = []
        self.responses["/repos/org/app/branches/main/protection"] = {"restrictions": {"apps": apps}}
        self.check_access(True, "classic main push restriction")
        apps.append(dict(id=7))
        self.check_access(False, "unverified")


class SetupTest(unittest.TestCase):
    def test_mac_only_respects_an_explicit_nightly_opt_out(self):
        system = hostsetup.MacOS(host.DEFAULT_USERS)
        with patch("sys.platform", "darwin"), patch("subprocess.run") as run:
            run.return_value.stdout = '"dev.kit.audit" => disabled'
            self.assertFalse(hostsetup.mac_nightly_disabled())
            run.return_value.stdout += '\n  "dev.kit.nightly" => disabled'
            files, commands = system.job_files(system.python)
            self.assertTrue(any("nightly" in path for path in files))
            self.assertNotIn("dev.kit.nightly", str(commands))
            self.assertIn("dev.kit.audit", str(commands))
            with patch.object(system, "job_files", return_value=({}, [])), patch.object(hostsetup, "host_os", return_value=system), \
                    patch.object(releasehost, "check_execution") as check:
                releasehost.reconcile_jobs(repair=False)
                self.assertEqual([call.args[1] for call in check.call_args_list],
                                 [name for name, _, _ in hostsetup.JOBS if name != "nightly"])

    def test_preview_from_unrelated_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            installed = root / "lib"
            installed.mkdir()
            (installed / "kit.pyz").touch()
            shortcut = root / "kit"
            shortcut.symlink_to(installed / "kit.pyz")
            with patch.object(hostsetup, "INSTALL_DIR", str(installed)), patch("sys.argv", [str(shortcut)]), \
                    patch("os.getcwd", return_value=str(root)):
                for args in ([], [], ["--pyz", str(root / "kit.pyz")]):
                    output = io.StringIO()
                    with redirect_stdout(output):
                        self.assertEqual(cli.main(["host", "setup"] + args), 0)
                    self.assertNotIn("cp " + str(installed / "kit.pyz"), output.getvalue())
                    self.assertEqual(str(root / "kit.pyz") in output.getvalue(), bool(args), output.getvalue())
                    (root / "kit.pyz").touch()
