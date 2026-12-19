"""The PR body shows plain ✅/⬜ marks (never checkboxes) that the preflight check still reads, and the Agent's login comes from its own token and is the user it pushes as."""
import base64
import os
import time
import unittest
from unittest import mock

import harness  # puts src/ on the import path

from kit import errors, github, preflight

HABITS = ["Plan first", "Script the chore", "Formal model"]


class CheckboxBodyTest(unittest.TestCase):
    def body(self):
        decided = {preflight.norm("Plan first"): ("applied", ""),
                   preflight.norm("Script the chore"): ("skipped", "nothing to script here"),
                   preflight.norm("Formal model"): ("waived", "Owner agreed")}
        return preflight.template(HABITS, decided)

    def test_applied_is_a_check_mark_and_the_rest_are_plain_squares_not_checkboxes(self):
        lines = self.body().splitlines()
        self.assertIn("- \u2705 Plan first: applied", lines)
        self.assertIn("- \u2b1c Script the chore: skipped: nothing to script here", lines)
        self.assertIn("- \u2b1c Formal model: waived: Owner agreed", lines)
        self.assertEqual(preflight.checkbox_lines(self.body()), {}, "nothing in the PR body looks like a sign-off box")

    def test_old_checkbox_bodies_still_parse(self):
        marks = preflight.parse_marks("- [x] Plan first: applied\n- [ ] Script the chore: skipped: none needed")
        self.assertEqual(marks[preflight.norm("Script the chore")], ("skipped", "none needed"))

    def test_check_and_parse_read_the_checkboxes(self):
        body = self.body()
        self.assertEqual(preflight.check_body(body, HABITS), [])
        marks = preflight.parse_marks(body)
        self.assertEqual(marks[preflight.norm("Plan first")], ("applied", ""))
        self.assertEqual(marks[preflight.norm("Script the chore")], ("skipped", "nothing to script here"))
        self.assertEqual(marks[preflight.norm("Formal model")], ("waived", "Owner agreed"))

    def test_a_skip_without_a_reason_still_fails_and_unmarked_stays_unmarked(self):
        body = preflight.template(["Formal model"], {}).replace(
            preflight.SECTION + "\n\n", preflight.SECTION + "\n\n- [x] Plan first: applied\n- [ ] Script the chore: skipped\n")
        problems = preflight.check_body(body, HABITS)
        self.assertEqual(len(problems), 2)
        self.assertTrue(any("Script the chore" in p and "without a reason" in p for p in problems))
        self.assertTrue(any("Formal model" in p and "not marked" in p for p in problems))

    def test_skips_still_reach_the_sign_off_box(self):
        items = preflight.sign_off_items(self.body(), HABITS, [], [])
        self.assertEqual([kind for kind, _ in items], ["skip", "waiver"])


class AgentLoginTest(unittest.TestCase):
    def agent(self, env, host=None):
        clean = {k: v for k, v in os.environ.items()
                 if k not in ("KIT_GITHUB_FAKE", "KIT_GITHUB_ACTOR") + github.AGENT_TOKEN_VARS}
        clean.update(env)
        calls = []

        def fake_call(self, method, path, data=None):
            calls.append((method, path, self._auth()))
            return {"login": "the-agent"}

        with mock.patch.dict(os.environ, clean, clear=True), mock.patch.object(github.RealGitHub, "_call", fake_call):
            gh = github.for_role("agent", host)
            return gh, gh.login, gh.login, calls

    def test_login_is_looked_up_from_the_env_token_once(self):
        gh, first, second, calls = self.agent({"KIT_AGENT_GITHUB_TOKEN": "tok-1"})
        self.assertEqual((first, second), ("the-agent", "the-agent"))
        self.assertEqual(calls, [("GET", "/user", "tok-1")])

    def test_env_token_needs_no_gh_login(self):
        with mock.patch.dict(os.environ, {"KIT_AGENT_GITHUB_TOKEN": "tok-2"}), \
                mock.patch.object(github.subprocess, "run", side_effect=AssertionError("gh must not run")):
            token, until = github.gh_token_source()()
        self.assertEqual(token, "tok-2")
        self.assertGreater(until, time.time())

    def test_a_login_named_in_the_host_config_is_used_without_a_lookup(self):
        gh, first, _, calls = self.agent({"KIT_AGENT_GITHUB_TOKEN": "tok-3"}, {"agent-login": "named-agent"})
        self.assertEqual(first, "named-agent")
        self.assertEqual(calls, [])


class PushAuthTest(unittest.TestCase):
    def push_user(self, gh):
        header = gh.git_env()["GIT_CONFIG_VALUE_0"]
        self.assertTrue(header.startswith("AUTHORIZATION: basic "))
        return base64.b64decode(header.split(" ", 2)[2]).decode()

    def test_the_agent_pushes_under_its_own_login_so_github_allows_workflow_files(self):
        gh = github.RealGitHub(lambda: ("agent-tok", time.time() + 3600), "the-agent")
        self.assertEqual(self.push_user(gh), "the-agent:agent-tok")

    def test_an_empty_login_refuses_instead_of_pushing_as_blank(self):
        gh = github.RealGitHub(lambda: ("tok", time.time() + 3600), "")
        with mock.patch.object(github.RealGitHub, "_call", return_value={"login": ""}), \
                self.assertRaises(errors.KitError) as caught:
            gh.git_env()
        self.assertIn("no GitHub login to push as", str(caught.exception))

    def test_the_gatekeeper_app_pushes_as_x_access_token(self):
        gh = github.RealGitHub(lambda: ("app-tok", time.time() + 3600), "kit-gatekeeper" + github.APP_SUFFIX)
        self.assertEqual(self.push_user(gh), "x-access-token:app-tok")


if __name__ == "__main__":
    unittest.main()
