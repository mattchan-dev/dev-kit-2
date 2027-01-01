import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import harness
from kit import appaccess, audit, cli, errors, github, host, hostsetup, releasehost, runner


class AuditTest(unittest.TestCase):
    def setUp(self):
        self.app = dict(id=3, app_id=7, app_slug="editor", repository_selection="all", permissions={"contents": "write"})
        self.rules = [dict(type=kind, ruleset_id=2, ruleset_source="org", ruleset_source_type="Organization")
                      for kind in ("pull_request", "update")]
        self.rules[0]["parameters"] = dict(required_approving_review_count=1, require_last_push_approval=True)
        self.detail = dict(id=2, source="org", source_type="Organization", enforcement="active", target="branch",
                           rules=self.rules, bypass_actors=[dict(actor_type="Integration", actor_id=8, bypass_mode="always")])
        self.responses = {
            "/orgs/org/installations": dict(total_count=1, installations=[self.app]),
            "/repos/org/app": dict(id=77, full_name="org/app", private=True, default_branch="main"),
            "/repos/org/app/branches/main": {"protected": True},
            "/repos/org/app/branches/main/protection": appaccess.NotFound("HTTP 404"),
            "/repos/org/app/rules/branches/main": self.rules,
            "/repos/org/app/rulesets/2": self.detail,
        }

    def read(self, method, path):
        self.assertEqual(method, "GET")
        self.assertFalse(path.startswith("/user/"))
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
        self.check_access(False, "Gatekeeper cannot confirm selected repository access")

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

    def test_release_acknowledgment_never_clears_ordinary_merge(self):
        from kit import automation, dashboard, settings
        policy = settings.load_text("role owner github=owner\nrole agent github=agent\n"
                                    "option release-source org/kit\noption release-repos org/app,org/kit\n")
        self.responses["/repos/org/app/branches/main"] = {"protected": False}
        self.responses["/repos/org/kit/branches/main"] = {"protected": True}
        self.responses["/repos/org/kit/branches/main/protection"] = appaccess.NotFound("HTTP 404")
        self.responses["/repos/org/kit/rules/branches/main"] = self.rules
        self.responses["/repos/org/kit/rulesets/2"] = self.detail
        gh = github.RealGitHub(None, "gate[bot]")
        gh._call = self.read
        plan = Mock(repos=["org/app", "org/kit"])
        gate = dict(self.app, id=27, app_id=28, app_slug="gate")
        self.responses["/orgs/org/installations"] = dict(total_count=2, installations=[self.app, gate])
        with patch.object(audit, "host_credentials", return_value=[]) as credentials:
            report = audit.run(plan.repos, policy, None, gh)
            audit.release_warning(report, policy, gh, [])
            self.assertIn("FLAG", audit.render(report))
            self.assertEqual(report["repos"]["org/app"][1]["role"], "Gatekeeper App")
            yes = dict(author="owner", id=7, body=report["command"], edited=False)
            for replies in ([], [dict(yes, author="other")], [dict(yes, edited=True)], [dict(yes, body="kit door yes")]):
                with self.assertRaises(errors.KitError):
                    audit.verify_release(plan, policy, None, gh, replies)
            known = audit.verify_release(plan, policy, None, gh, [yes])
            self.assertFalse(known["ok"])
            self.assertFalse(automation.audit_detail(known, 0)[0])
            self.assertEqual(known["acknowledgment"], 7)
            self.assertEqual(len(audit.render(known).splitlines()), 1)
            data = dict(warning=known["warning"], repos=[], queues={}, hosts=[])
            with patch.object(dashboard, "host_body", return_value=""):
                self.assertIn("editor[bot]", dashboard.cards(data)["host"])
            for rule in self.rules:
                rule.update(ruleset_source_type="Repository", ruleset_source="org/kit")
            self.detail.update(source_type="Repository", source="org/kit", updated_at="2026-01-01T00:00:00Z")
            del self.detail["bypass_actors"]
            self.responses["/repos/org/kit"] = dict(private=False, id=88, default_branch="main", full_name="org/kit")
            report = audit.run(plan.repos, policy, None, gh)
            audit.release_warning(report, policy, gh, [yes])
            self.assertIn("ruleset 2", report["warning"])
            self.assertNotIn("acknowledgment", report)
            yes["body"] = report["command"]
            self.assertFalse(audit.verify_release(plan, policy, None, gh, [yes])["ok"])
            with patch.dict(self.detail, updated_at="2026-01-01T01:00:00Z"), self.assertRaises(errors.KitError):
                audit.verify_release(plan, policy, None, gh, [yes])
            credentials.return_value = [dict(kind="host credential", name="runner", permission="write")]
            mixed = audit.run(plan.repos, policy, None, gh)
            audit.release_warning(mixed, policy, gh, [yes])
            self.assertIn("editor[bot] can write directly", mixed["warning"])
            self.assertIn("host credential", audit.render(mixed))
            self.assertNotIn("command", mixed)
            self.assertNotIn("acknowledgment", mixed)
            self.assertFalse(automation.audit_detail(mixed, 0)[0])
            from kit import commands
            machine = host.Host(host.parse_rows("\n".join("repo " + repo for repo in plan.repos)))
            with patch.object(host, "load", return_value=machine), patch.object(commands.github, "for_role"), \
                    patch.object(commands.runner, "Workspace"), patch.object(audit, "run", return_value=mixed), \
                    patch.object(audit, "release_warning"), patch.object(audit, "save"), redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["audit", "--all", "--scheduled"]), 1)
            with self.assertRaises(errors.KitError):
                audit.verify_release(plan, policy, None, gh, [yes])
            credentials.return_value = []
            for change in (dict(id=91), dict(app_id=18), dict(permissions={"contents": "write", "issues": "write"})):
                with patch.dict(self.app, change), self.assertRaises(errors.KitError):
                    audit.verify_release(plan, policy, None, gh, [yes])
            with patch.dict(self.responses, {"/orgs/org/installations": dict(total_count=3, installations=[
                    self.app, gate, dict(self.app, app_slug="another", app_id=21, id=4)])}), self.assertRaises(errors.KitError):
                audit.verify_release(plan, policy, None, gh, [yes])
            for endpoint, value in (("/repos/org/app", dict(id=77, private=False, full_name="org/app", default_branch="main")),
                                    ("/repos/org/app/branches/main", errors.KitError("HTTP 403")),
                                    ("/repos/org/kit/branches/main", {"protected": False})):
                with patch.dict(self.responses, {endpoint: value}), self.assertRaises(errors.KitError):
                    audit.verify_release(plan, policy, None, gh, [yes])

    def test_warning_groups_only_repositories_with_the_same_writers(self):
        from kit import settings
        policy = settings.load_text("role owner github=owner\noption release-source org/kit\n"
                                    "option release-repos org/kit,org/a,org/b,org/c\n")
        writer = dict(kind="app", name="first", permission=appaccess.DIRECT, scope="snapshot", role="unexpected")
        report = dict(ok=False, repos={"org/kit": [], "org/a": [writer], "org/b": [dict(writer, name="second")],
                                      "org/c": [writer]})
        audit.release_warning(report, policy, None, [])
        self.assertIn("first can write directly to main in org/a, org/c.", report["warning"])
        self.assertIn("second can write directly to main in org/b.", report["warning"])

    def test_scheduled_health_and_manual_audit_have_separate_verdicts(self):
        from kit import commands
        report = dict(ok=False, repos={}, warning="known", command="example", acknowledgment=1)
        machine = host.Host(host.parse_rows("repo org/app"))
        with patch.object(host, "load", return_value=machine), patch.object(commands.github, "for_role"), \
                patch.object(commands.runner, "Workspace"), patch.object(audit, "run", return_value=report), \
                patch.object(audit, "release_warning"), patch.object(audit, "save"), redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["audit", "--all"]), 1)
            self.assertEqual(cli.main(["audit", "--all", "--scheduled"]), 0)
            del report["acknowledgment"]
            self.assertEqual(cli.main(["audit", "--all", "--scheduled"]), 1)

    def test_unreadable_installations_preserve_other_writers(self):
        self.responses["/repos/org/app/collaborators"] = [dict(login="writer", permissions=dict(push=True))]
        self.responses["/orgs/org/installations"] = errors.KitError("HTTP 403")
        self.check_access(False, "writer")
        self.check_access(False, "unverified")

    def test_partial_installation_page_keeps_known_writer_but_blocks_release(self):
        from kit import settings
        policy = settings.load_text("role owner github=owner\noption release-source org/kit\noption release-repos org/kit,org/app\n")
        self.responses["/repos/org/app/branches/main"] = {"protected": False}
        gh = github.RealGitHub(None, "gate[bot]")
        gh._call = self.read
        rows = [self.app] + [dict(app_slug="reader", permissions={"contents": "read"})] * 99
        self.responses["/orgs/org/installations"] = dict(total_count=101, installations=rows)
        with patch.object(audit, "host_credentials", return_value=[]):
            report = audit.run(["org/app"], policy, None, gh)
        report["repos"]["org/kit"] = []
        audit.release_warning(report, policy, gh, [])
        self.assertFalse(report["ok"])
        self.assertIn("editor[bot] can write directly", report["warning"])
        self.assertIn("incomplete installations", report["warning"])
        self.assertNotIn("command", report)

    def test_malformed_installations_never_hide_another_writer(self):
        from kit import settings
        policy = settings.load_text("role owner github=owner\noption release-source org/kit\noption release-repos org/kit,org/app\n")
        self.responses["/repos/org/app/branches/main"] = {"protected": False}
        gh = github.RealGitHub(None, "gate[bot]")
        gh._call = self.read
        for bad in (None, {}, dict(app_slug=42), dict(app_slug="gate", permissions={}),
                    dict(app_slug="other", permissions=dict(administration=None))):
            for rows in ([bad, self.app], [self.app, bad]):
                self.responses["/orgs/org/installations"] = dict(total_count=2, installations=rows)
                with patch.object(audit, "host_credentials", return_value=[]):
                    report = audit.run(["org/app"], policy, None, gh)
                report["repos"]["org/kit"] = []
                audit.release_warning(report, policy, gh, [])
                self.assertFalse(report["ok"])
                self.assertIn("unverified", report["warning"])
                self.assertIn("editor[bot] can write directly", report["warning"])
                self.assertNotIn("command", report)

    def test_invalid_admin_permission_is_never_safe(self):
        for contents in ("read", "write"):
            self.app["permissions"] = dict(contents=contents, administration=None)
            self.check_access(False, "unknown installation permissions")

    def test_retargeted_rules_cannot_clear_main(self):
        original = self.read
        def changed(method, path):
            if path.startswith("/repos/org/app/rulesets/"):
                self.responses["/repos/org/app/rules/branches/main"] = []
                self.detail["conditions"] = {"ref_name": {"include": ["refs/heads/other"]}}
            return original(method, path)
        self.read = changed
        self.check_access(False, "effective main rules changed")

    def test_failed_comment_lookup_keeps_warning_and_blocks_health(self):
        from kit import automation, commands, settings
        machine = Mock()
        policy = settings.load_text("role owner github=owner\noption release-source org/kit\noption release-repos org/kit,org/app\n")
        writer = dict(kind="app", name="writer", permission=appaccess.DIRECT, scope="snapshot", role="unexpected")
        report = dict(ok=False, repos={"org/kit": [], "org/app": [writer]})
        with tempfile.TemporaryDirectory() as folder, patch.object(commands.hostmod, "load", return_value=machine), \
                patch.object(commands.github, "for_role") as session, patch.object(commands.runner, "Workspace") as workspace, \
                patch.object(audit, "run", return_value=report), redirect_stdout(io.StringIO()) as output:
            machine.state_dir.return_value = folder
            machine.repos.return_value = host.parse_rows("repo org/kit\nrepo org/app")
            workspace.return_value.settings_at.return_value = policy
            session.return_value.find_issue.return_value = 1
            session.return_value.list_comments.side_effect = errors.KitError("HTTP 403")
            self.assertEqual(cli.main(["audit", "--all", "--scheduled"]), 1)
            saved = json.loads(Path(folder, "audit.json").read_text())
            self.assertIn("writer can write directly", saved["warning"])
            self.assertIn("could not be verified", output.getvalue())
            self.assertNotIn("acknowledgment", saved)
            self.assertFalse(automation.audit_detail(saved, 0)[0])

    def test_scoped_audit_keeps_full_warning_and_merge_block(self):
        from kit import automation, commands, dashboard
        machine = Mock()
        machine.repos.return_value = host.parse_rows("repo org/a\nrepo org/b")
        full = dict(ok=False, repos={"org/a": [], "org/b": []}, warning="Known access", acknowledgment=1)
        clean = dict(ok=True, repos={"org/a": []})
        with tempfile.TemporaryDirectory() as folder, patch.object(commands.hostmod, "load", return_value=machine), \
                patch.object(commands.github, "for_role"), patch.object(commands.runner, "Workspace"), \
                patch.object(audit, "run", side_effect=[full, clean, dict(clean, ok=False)]), \
                patch.object(audit, "release_warning"), patch.object(dashboard, "cached", return_value=[]), \
                patch.object(dashboard, "queue_view", return_value={}), patch.object(dashboard, "log_tails", return_value=[]), \
                patch.object(dashboard, "latest_health"), redirect_stdout(io.StringIO()):
            machine.state_dir.return_value = folder
            self.assertEqual(cli.main(["audit", "--all", "--scheduled"]), 0)
            for code in (0, 1):
                self.assertEqual(cli.main(["audit", "--repo", "org/a"]), code)
                self.assertEqual(dashboard.snapshot()["warning"], "Known access")
                report = json.loads(Path(folder, "audit.json").read_text())
                self.assertFalse(automation.audit_detail(report, 0)[0])

    def test_pr_without_update_restriction_requires_actual_approval(self):
        self.rules.pop()
        rule = self.rules[0]
        del rule["parameters"]
        self.check_access(False, "unverified")
        for count in (0, -1, None, True, "1"):
            rule["parameters"] = dict(required_approving_review_count=count, require_last_push_approval=True)
            self.check_access(False, "unverified")
        for dismiss, last_push in ((False, False), (False, True), (True, False), (True, True)):
            rule["parameters"] = dict(required_approving_review_count=1, dismiss_stale_reviews_on_push=dismiss,
                                      require_last_push_approval=last_push)
            fresh = dismiss or last_push
            self.check_access(fresh, "requires a PR with approval" if fresh else "unverified")

    def test_inconsistent_rule_details_never_authorize_a_writer(self):
        self.rules.pop()
        for changed in (dict(required_approving_review_count=0), dict(require_last_push_approval=False),
                        dict(required_approving_review_count=True)):
            detail = dict(self.rules[0], parameters=dict(self.rules[0]["parameters"], **changed))
            self.detail["rules"] = [detail]
            self.check_access(False, "contradictory")
        self.detail["rules"] = self.rules * 2
        self.check_access(False, "contradictory")

    def test_restricted_installation_is_bound_to_acknowledgment(self):
        from kit import settings
        policy = settings.load_text("role owner github=owner\noption release-source org/app\noption release-repos org/app,org/b\n")
        gh = github.RealGitHub(None, "gate[bot]")
        gh._call = self.read
        direct = dict(kind="app", name="other", permission=appaccess.DIRECT, scope="snapshot", role="unexpected")
        def report(comments):
            writer = gh.write_identities("org/app")[0]
            self.assertEqual(audit.classify(writer, "owner", "gate[bot]"), "branch writer")
            result = dict(ok=False, repos={"org/app": [dict(writer, role="branch writer")], "org/b": [direct]})
            audit.release_warning(result, policy, gh, comments)
            return result
        replies = [dict(author="owner", id=7, edited=False, body=report([])["command"])]
        self.assertEqual(report(replies)["acknowledgment"], 7)
        with patch.dict(self.detail, updated_at="2026-01-01T01:00:00Z"):
            self.assertEqual(report(replies)["acknowledgment"], 7)
        for change in (dict(id=9), dict(permissions={"contents": "write", "issues": "write"})):
            with patch.dict(self.app, change):
                self.assertNotIn("acknowledgment", report(replies))

    def test_each_restriction_and_combined_rules(self):
        update = self.rules.pop()
        self.check_access(True, "requires a PR")
        review = self.rules.pop()
        self.rules.append(update)
        self.check_access(True, "updates restricted")
        self.rules.append(dict(review, ruleset_id=3))
        self.responses["/repos/org/app/rulesets/3"] = dict(self.detail, id=3, bypass_actors=[
            dict(actor_type="Integration", actor_id=7, bypass_mode="always")])
        self.check_access(True, "updates restricted")

    def test_classic_restrictions(self):
        self.rules.clear()
        apps = []
        self.responses["/repos/org/app/branches/main/protection"] = {"restrictions": {"apps": apps}}
        self.check_access(True, "classic main push restriction")
        self.rules.append(dict(type="deletion"))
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

    def test_archive_named_shortcut_can_target_an_extensionless_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            target = root / "version-15"
            target.touch()
            shortcut = root / "bin" / "kit.pyz"
            shortcut.parent.mkdir()
            shortcut.symlink_to(target)
            (root / "kit.pyz").touch()
            with patch("sys.argv", [str(shortcut)]), patch("os.getcwd", return_value=str(root)):
                self.assertEqual(runner.running_pyz(), str(target))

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
