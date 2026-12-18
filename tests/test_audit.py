"""`kit audit` with an app the Owner allows in kit-settings: ok only while the rules on main hold its pushes back."""
import unittest

import harness

from kit import audit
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

    def test_an_allowed_app_is_flagged_when_main_has_no_rule_that_stops_pushes(self):
        report, text, _ = audit_with(SETTINGS + ALLOW, {"blocked": False, "bypass": []})
        self.assertFalse(report["ok"])
        self.assertIn("no rule on main stops direct pushes", text)

    def test_an_allowed_app_is_flagged_when_others_may_skip_the_rules(self):
        report, text, _ = audit_with(SETTINGS + ALLOW, {"blocked": True, "bypass": SAFE["bypass"] + ["Integration:42"]})
        self.assertFalse(report["ok"])
        self.assertIn("others may skip the rules on main: Integration:42", text)

    def test_an_allowed_app_is_flagged_when_the_bypass_list_cannot_be_read(self):
        report, text, _ = audit_with(SETTINGS + ALLOW, {"blocked": True, "bypass": None})
        self.assertFalse(report["ok"])
        self.assertIn("Administration access", text)

    def test_a_writer_row_with_the_bot_suffix_names_the_same_app(self):
        report, text, _ = audit_with(SETTINGS + "role writer app=claude[bot]\n", SAFE)
        self.assertTrue(report["ok"], text)


if __name__ == "__main__":
    unittest.main()
