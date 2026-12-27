"""The PR body shows plain ✅/⬜ marks (never checkboxes) that the preflight check still reads, and the Agent's login comes from its own token and is the user it pushes as."""
import base64
import os
import time
import unittest
from unittest import mock

import harness  # puts src/ on the import path

from kit import errors, generate, github, prcmd, preflight, proofs, review, watch

HABITS = ["Plan first", "Script the chore", "Formal model"]


class DescriptionTest(unittest.TestCase):
    def test_fence_needs_matching_close(self):
        fence = proofs.fence_after("~~~~md", "")
        self.assertEqual(fence, "~~~~")
        for line in ("~~~", "```", "~~~~text"):
            self.assertEqual(proofs.fence_after(line, fence), fence)
        self.assertEqual(proofs.fence_after("~~~~~", fence), "")

    def test_handwritten_evidence_link_in_generated_body_survives_multiple_refreshes(self):
        def update(previous):
            return prcmd.build_body("Title", "", "session: test:new", [], HABITS, previous,
                                    evidence=proofs.body_section(None, False))

        link = "[Manual check](https://example.org/result)\n\n```md\n## Output\nOK\n```"
        previous = update("").replace("## Preflight", link + "\n\n## Preflight")
        self.assertEqual(proofs.handwritten_evidence(previous), link.splitlines())
        for result in ("First run", "Second run"):
            previous = proofs.with_runner_results(update(previous), result)
            self.assertEqual(previous.count(link), 1)
            self.assertEqual(previous.count("No author test results"), 1)
            self.assertEqual(previous.count(proofs.RUNNER_RESULTS), 1)
        self.assertNotIn("First run", previous)

    def test_summary_position_survives_replacing_description(self):
        for summary in ("#123 Fix receipt downloads", "- Fix receipts", "# Fix receipts", "### Fix receipts"):
            body = prcmd.build_body("Title", summary, "session: test:new", [], HABITS, "", description="Old")
            for description in (None, "New"):
                body = prcmd.build_body("Title", "", "session: test:new", [], HABITS, body, description=description)
                self.assertEqual(body.splitlines()[0], summary)
                self.assertEqual(body.count(summary), 1)

    def test_subheadings_in_an_authored_field_use_level_three(self):
        with self.assertRaisesRegex(errors.KitError, "###"):
            prcmd.validate_prose("A new page\n\n## Rollout\nToday", {})
        prcmd.validate_prose("A new page\n\n### Rollout\nToday\n```\n## A code example\n```", {})
        text = "A new page\n\n### Rollout\nToday"
        previous = ""
        for _ in range(2):
            previous = prcmd.introduction("Title", "", previous, text, text)
            self.assertEqual(previous.count("### Rollout"), 2)
        self.assertNotIn("Rollout", prcmd.introduction("Title", "", previous, "Changed", ""))

    def test_editing_one_section_keeps_independent_sections_and_examples(self):
        extra = "## What changes for authors\n\nUse the form.\n\n## Review scope\n\nOnly this form."
        previous = "Summary\n\n## ELI10\n\nOld.\n\n" + extra + "\n\n## Technical details\n\nOld API.\n\n## Rollout\n\nTomorrow.\n\nsession: test:old"
        for text in ("New.", "Newer."):
            previous = prcmd.build_body("Title", "", "session: test:new", [], HABITS, previous,
                                        description=text, technical_details="New API.")
            self.assertEqual(previous.count(extra), 1)
            self.assertEqual(previous.count("## Rollout\n\nTomorrow."), 1)
            self.assertIn("## ELI10\n\n" + text, previous)
            self.assertNotIn("Old", previous)
        example = "Summary\n\n## ELI10\n\nExample\n\n```\n## Example heading\n```"
        self.assertNotIn("Example", prcmd.introduction("Title", "", example, "New.", None))

    def test_generated_commit_identity_is_only_a_fallback_for_automated_prs(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(review.author_session(prcmd.session_line()))
            os.environ["CODEX_THREAD_ID"] = "author"
            self.assertEqual(prcmd.session_line(generated_in="/unused"), "session: codex:author")

    def test_authored_test_notes_survive_repeated_edits_separately_from_runner_output(self):
        notes = "Three passed. [Log](https://example.org/log)"
        previous = "Summary\n\nOld text\n\n## Testing and evidence\n\n" + notes + "\n\nsession: test:old"
        previous = proofs.with_runner_results(previous, "Old run")
        for output in ("First run", "Second run"):
            previous = prcmd.build_body("Title", "Summary", "session: test:new", [], HABITS, previous,
                                        description="New text", evidence=proofs.body_section(None, False))
            previous = proofs.with_runner_results(previous, output)
            self.assertEqual(previous.count(proofs.RUNNER_RESULTS), 1)
            self.assertIn(output + " " + proofs.RUNNER_RESULTS, previous)
            self.assertNotIn("pending", previous)
            self.assertEqual(previous.count(notes), 1)
            self.assertEqual(previous.count("## Testing and evidence"), 1)
            self.assertLess(previous.index(notes), previous.index("session:"))
        self.assertNotIn("First run", previous)

    def test_updating_a_legacy_pr_keeps_free_form_paragraphs_once(self):
        story = "A long check delays approved changes.\n\nA separate job can merge ready PRs."
        previous = "Faster merges\n\n" + story + "\n\n## Technical details\n\nTwo jobs\n\nsession: test:old"
        for _ in range(2):
            previous = prcmd.build_body("Title", "Quick merges", "session: test:new", [], HABITS, previous)
            self.assertEqual(previous.count(story), 1)
            self.assertEqual(previous.count("Two jobs"), 1)

    def test_agents_can_publish_their_own_pr_but_cannot_approve_it(self):
        rules = generate.agents_section()
        self.assertIn("open or update the PR without asking for permission", rules)
        self.assertIn("do not approve or merge a PR", rules)

    def test_agents_explain_the_outcome_on_first_and_later_pushes(self):
        for prompt in (generate.agents_section(), watch.AGENT_PROMPT):
            for flag in ("ELI10", "--description", "--technical-details"):
                self.assertIn(flag, prompt)

    def test_an_update_preserves_the_story_before_machine_details(self):
        previous = preflight.with_sign_off_link("Find receipts\n\nsession: test:old\n", "link")
        explanation = "Customers used to call support.\n\nThey can now download a receipt."
        body = prcmd.build_body("Title", "", "session: test:one", [], HABITS, previous,
                                description=explanation, technical_details="Reuses the payment API.")
        updated = prcmd.build_body("Title", "Download receipts", "session: test:two", [], HABITS,
                                   body.replace("\n", "\r\n"), evidence=["Evidence"])
        self.assertEqual(updated.splitlines()[2], "Download receipts")
        self.assertTrue(updated.startswith(preflight.SIGN_OFF_LINK_MARKER))
        fields = [prcmd.DESCRIPTION, explanation, prcmd.TECHNICAL_DETAILS, "Reuses the payment API.", "session:", "Evidence", preflight.SECTION]
        self.assertEqual([updated.count(field) for field in fields], [1] * len(fields))
        self.assertEqual([updated.index(field) for field in fields], sorted(updated.index(field) for field in fields))
        self.assertEqual(review.author_session(updated), ("test", "two"))
        replaced = prcmd.build_body("Title", "", "session: test:three", [], HABITS, updated,
                                    description="Receipts arrive by email.", technical_details="")
        self.assertNotIn(explanation, replaced)
        self.assertNotIn(prcmd.TECHNICAL_DETAILS, replaced)
        self.assertIn("Receipts arrive by email.", replaced)

    def test_a_single_line_needs_no_empty_headings_and_a_long_summary_keeps_its_explanation(self):
        self.assertEqual(prcmd.introduction("Title", "Short", "", None, None), "Short")
        self.assertEqual(prcmd.introduction("Title", "Short\n\nLonger", "", None, None), "Short\n\n## ELI10\n\nLonger")

    def test_reject_secret_or_conflicting_metadata_without_echoing_it(self):
        for text in ("private example", "session: other:id", "## Preflight", "<!-- kit:sign-off-link -->", "My note " + proofs.RUNNER_RESULTS,
                     prcmd.DESCRIPTION, prcmd.TECHNICAL_DETAILS, "## Testing and evidence", "```python\nprint()"):
            with self.assertRaises(errors.KitError) as raised:
                prcmd.validate_prose(text, {"VALUE": "private example"})
            self.assertNotIn(text, str(raised.exception))
        prcmd.validate_prose("A small example\n\n```\nhello\n```", {})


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
