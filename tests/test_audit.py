"""`kit audit` with an app the Owner allows in kit-settings: ok only while a Restrict updates rule holds its pushes and merges
back; and how the real GitHub client reads that rule and its bypass list."""
import unittest

import harness

from kit import audit, errors, github
from kit.settings import load_text

SETTINGS = "role owner github=owner\nrole gatekeeper app=kit-gatekeeper can-write=main\n"
ALLOW = "role writer app=claude\n"
SAFE = {"blocked": True, "bypass": ["app:kit-gatekeeper[bot]", "role:admin"]}


class StubHost:
    def users(self):
        return {}


class StubGitHub:
    def __init__(self, guard):
        self.guard = guard
        self.asked = []

    def write_identities(self, repo):
        return [{"kind": "user", "name": "owner", "permission": "admin"},
                {"kind": "app", "name": "kit-gatekeeper[bot]", "permission": "write"},
                {"kind": "app", "name": "claude[bot]", "permission": "write"}]

    def main_guard(self, repo, branch, app_login):
        self.asked.append((repo, branch, app_login))
        return self.guard


def audit_with(settings_text, guard):
    gh = StubGitHub(guard)
    report = audit.run(["org/app"], load_text(settings_text), StubHost(), gh)
    return report, audit.render(report), gh


class AllowedWriterTest(unittest.TestCase):
    def test_an_app_with_no_row_is_flagged(self):
        report, text, gh = audit_with(SETTINGS, SAFE)
        self.assertFalse(report["ok"])
        self.assertIn("FLAG unexpected", text)
        self.assertEqual(gh.asked, [], "the rules are only read when an app is allowed")

    def test_an_allowed_app_passes_while_only_the_gatekeeper_and_admins_skip_the_rules(self):
        report, text, gh = audit_with(SETTINGS + ALLOW, SAFE)
        self.assertTrue(report["ok"], text)
        self.assertIn("allowed writer", text)
        self.assertIn("ok (allowed in kit-settings", text)
        self.assertIn("PASS", text)
        self.assertEqual(gh.asked, [("org/app", "main", "kit-gatekeeper[bot]")])

    def test_an_allowed_app_is_flagged_when_main_has_no_restrict_updates_rule(self):
        report, text, _ = audit_with(SETTINGS + ALLOW, {"blocked": False, "bypass": []})
        self.assertFalse(report["ok"])
        self.assertIn("no Restrict updates rule on main stops pushes and merges", text)

    def test_an_allowed_app_is_flagged_when_others_may_skip_the_rules(self):
        report, text, _ = audit_with(SETTINGS + ALLOW, {"blocked": True, "bypass": SAFE["bypass"] + ["Integration:42"]})
        self.assertFalse(report["ok"])
        self.assertIn("others may skip the rules on main: Integration:42", text)

    def test_an_allowed_app_is_flagged_when_the_bypass_list_cannot_be_read(self):
        report, text, _ = audit_with(SETTINGS + ALLOW, {"blocked": True, "bypass": None})
        self.assertFalse(report["ok"])
        self.assertIn("Administration: Read-only", text)

    def test_a_writer_row_with_the_bot_suffix_names_the_same_app(self):
        report, text, _ = audit_with(SETTINGS + "role writer app=claude[bot]\n", SAFE)
        self.assertTrue(report["ok"], text)


class CannedGitHub(github.RealGitHub):
    """The real client with GitHub's answers canned: path -> JSON, or an HTTP status to fail with."""

    def __init__(self, answers):
        super().__init__(lambda: ("unused", 0.0), "agent")
        self.answers = answers

    def _call(self, method, path, data=None):
        answer = self.answers[path.split("?")[0]]
        if isinstance(answer, int):
            raise errors.KitError("GitHub %s %s failed: HTTP %d" % (method, path, answer))
        return answer


BRANCH_RULES = "/repos/org/app/rules/branches/main"
APP = "/apps/kit-gatekeeper"
RULESET = "/repos/org/app/rulesets/7"
BYPASS = [{"actor_type": "Integration", "actor_id": 99, "bypass_mode": "always"},
          {"actor_type": "RepositoryRole", "actor_id": 5, "bypass_mode": "always"},
          {"actor_type": "OrganizationAdmin", "actor_id": 1, "bypass_mode": "always"}]


def guard_of(answers):
    return CannedGitHub(answers).main_guard("org/app", "main", "kit-gatekeeper[bot]")


class RealMainGuardTest(unittest.TestCase):
    def test_a_restrict_updates_rule_names_the_gatekeeper_and_admins_as_its_bypass(self):
        guard = guard_of({BRANCH_RULES: [{"type": "update", "ruleset_id": 7}, {"type": "pull_request", "ruleset_id": 8}],
                          APP: {"id": 99}, RULESET: {"id": 7, "bypass_actors": BYPASS}})
        self.assertEqual(guard, {"blocked": True, "bypass": ["app:kit-gatekeeper[bot]", "org-admin", "role:admin"]})

    def test_a_pull_request_rule_alone_does_not_hold_a_writer_back(self):
        guard = guard_of({BRANCH_RULES: [{"type": "pull_request", "ruleset_id": 8},
                                         {"type": "required_status_checks", "ruleset_id": 8}]})
        self.assertEqual(guard, {"blocked": False, "bypass": []})

    def test_another_app_or_role_on_the_bypass_list_is_named(self):
        guard = guard_of({BRANCH_RULES: [{"type": "update", "ruleset_id": 7}], APP: {"id": 99},
                          RULESET: {"bypass_actors": BYPASS + [{"actor_type": "Integration", "actor_id": 42},
                                                               {"actor_type": "RepositoryRole", "actor_id": 4}]}})
        self.assertEqual(guard["bypass"], ["Integration:42", "RepositoryRole:4", "app:kit-gatekeeper[bot]", "org-admin",
                                           "role:admin"])

    def test_an_unknown_gatekeeper_id_leaves_its_bypass_entry_unnamed(self):
        guard = guard_of({BRANCH_RULES: [{"type": "update", "ruleset_id": 7}], APP: 404,
                          RULESET: {"bypass_actors": BYPASS[:1]}})
        self.assertEqual(guard["bypass"], ["Integration:99"])

    def test_a_ruleset_the_client_cannot_read_means_the_bypass_list_is_unknown(self):
        rules = {BRANCH_RULES: [{"type": "update", "ruleset_id": 7}], APP: {"id": 99}}
        self.assertEqual(guard_of(dict(rules, **{RULESET: 403})), {"blocked": True, "bypass": None})
        self.assertEqual(guard_of(dict(rules, **{RULESET: {"id": 7}})), {"blocked": True, "bypass": None})


if __name__ == "__main__":
    unittest.main()
