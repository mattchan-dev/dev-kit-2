"""A kit comment box is found only by its first line and its author, so a comment that quotes the box's tag (an
Agent's pasted proof log) never makes the Runner post a new box on every poll."""
import json
import os
import sys
import unittest
from unittest import mock

from harness import ROOT, SandboxTest

from kit import github, preflight

sys.path.insert(0, os.path.join(ROOT, "scripts"))
import dedupe_kit_comments  # noqa: E402

QUOTING = "<!-- kit:author-evidence -->\n### Author evidence\n\n```\nsign-off box:\n%s\n### Sign-off box\n```\n" % preflight.SIGN_OFF_MARKER


def boxes(sb, number):
    with open(sb.state) as handle:
        state = json.load(handle)
    return [c for c in state["comments"] if c["number"] == number and c["revisions"][-1]["body"].startswith(preflight.SIGN_OFF_MARKER)]


class QuotedTagTest(SandboxTest):
    def test_an_agent_comment_quoting_the_tag_gets_no_box_per_poll(self):
        sb = self.sb
        sb.branch("quote")
        sb.commit({"app/main.py": "print('quoted')\n"}, "Quote the tag")
        number = sb.open_pr("Quote the tag", marks=["Plan first: skipped (tiny)"])
        sb.fake("agent").add_comment("org/app", number, QUOTING)
        for _ in range(3):
            sb.poll()
        self.assertEqual(len(boxes(sb, number)), 1, "one box, refreshed in place")
        found = sb.fake("x").find_comment("org/app", number, preflight.SIGN_OFF_MARKER)
        self.assertEqual(found["author"], "kit-gatekeeper[bot]")


class MatchingTest(unittest.TestCase):
    def test_same_login_ignores_the_bot_suffix_and_case(self):
        self.assertTrue(github.same_login("kit-gatekeeper[bot]", "kit-gatekeeper"))
        self.assertTrue(github.same_login("Kit-Gatekeeper", "kit-gatekeeper[bot]"))
        self.assertFalse(github.same_login("mattchantk-agent", "kit-gatekeeper"))

    def test_only_a_body_that_starts_with_the_marker_matches(self):
        self.assertTrue(github.starts_with_marker("\n<!-- kit:sign-off -->\nbox", "<!-- kit:sign-off -->"))
        self.assertFalse(github.starts_with_marker(QUOTING, "<!-- kit:sign-off -->"))
        self.assertFalse(github.starts_with_marker(None, "<!-- kit:sign-off -->"))

    def test_real_github_upsert_edits_its_own_newest_box_and_skips_a_quote(self):
        gh = github.RealGitHub.__new__(github.RealGitHub)
        gh.login = "kit-gatekeeper"
        comments = [{"id": 1, "node_id": "a", "user": {"login": "mattchantk-agent"}, "body": QUOTING},
                    {"id": 2, "node_id": "b", "user": {"login": "kit-gatekeeper[bot]"}, "body": preflight.SIGN_OFF_MARKER + "\nold"},
                    {"id": 3, "node_id": "c", "user": {"login": "kit-gatekeeper[bot]"}, "body": preflight.SIGN_OFF_MARKER + "\nnew"}]
        calls = []
        with mock.patch.object(gh, "_pages", return_value=comments), \
                mock.patch.object(gh, "_call", side_effect=lambda *a: calls.append(a) or {"id": 9}):
            self.assertEqual(gh.find_comment("o/r", 5, preflight.SIGN_OFF_MARKER)["id"], 3)
            self.assertEqual(gh.upsert_comment("o/r", 5, preflight.SIGN_OFF_MARKER, preflight.SIGN_OFF_MARKER + "\nnewer"), 3)
        self.assertEqual(calls, [("PATCH", "/repos/o/r/issues/comments/3", {"body": preflight.SIGN_OFF_MARKER + "\nnewer"})])


class DedupeScriptTest(unittest.TestCase):
    def test_keeps_the_newest_own_box_and_never_touches_other_comments(self):
        comments = [{"id": 1, "user": {"login": "kit-gatekeeper[bot]"}, "body": preflight.SIGN_OFF_MARKER + "\na"},
                    {"id": 2, "user": {"login": "mattchantk-agent"}, "body": QUOTING},
                    {"id": 3, "user": {"login": "kit-gatekeeper[bot]"}, "body": "<!-- kit:status -->\nstatus"},
                    {"id": 4, "user": {"login": "MattChanTK"}, "body": preflight.SIGN_OFF_MARKER + "\nowner copy"},
                    {"id": 5, "user": {"login": "kit-gatekeeper[bot]"}, "body": preflight.SIGN_OFF_MARKER + "\nb"},
                    {"id": 6, "user": {"login": "kit-gatekeeper[bot]"}, "body": preflight.SIGN_OFF_MARKER + "\nc"}]
        extra = dedupe_kit_comments.extra_copies(comments, preflight.SIGN_OFF_MARKER, "kit-gatekeeper")
        self.assertEqual([c["id"] for c in extra], [1, 5])


if __name__ == "__main__":
    unittest.main()
