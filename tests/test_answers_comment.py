"""One comment per `kit answer` call, holding every answer of a push and ending with a link to the sign-off box; the
PR body starts with that link."""
import unittest
from unittest.mock import patch

from harness import Sandbox

from kit import commands, errors, preflight, prcmd, runner, tofix

REPO = "org/app"


class SignOffLinkTest(unittest.TestCase):
    def test_the_link_line_is_replaced_not_repeated(self):
        url = preflight.sign_off_url(REPO, 7, 42)
        self.assertEqual(url, "https://github.com/org/app/pull/7#issuecomment-42")
        once = preflight.with_sign_off_link("Summary\n\nsession: x\n", url)
        self.assertTrue(once.startswith(preflight.SIGN_OFF_LINK_MARKER + "**Owner:** [sign-off box](%s)\n\nSummary\n" % url), once)
        self.assertEqual(preflight.with_sign_off_link(once, url), once)
        moved = preflight.with_sign_off_link(once, preflight.sign_off_url(REPO, 7, 43))
        self.assertEqual(moved.count(preflight.SIGN_OFF_LINK_MARKER), 1)
        self.assertIn("#issuecomment-43", moved)
        self.assertEqual(preflight.split_sign_off_link(once)[1], "Summary\n\nsession: x\n")
        self.assertEqual(preflight.split_sign_off_link("Summary\n"), ("", "Summary\n"))

    def test_a_link_line_moved_down_by_other_text_comes_back_to_the_top_once(self):
        url = preflight.sign_off_url(REPO, 7, 42)
        pushed_down = "<!-- note -->\nRequested by someone\n\n" + preflight.with_sign_off_link("Summary\n", url)
        again = preflight.with_sign_off_link(pushed_down, url)
        self.assertEqual(again.count(preflight.SIGN_OFF_LINK_MARKER), 1, again)
        self.assertTrue(again.startswith(preflight.SIGN_OFF_LINK_MARKER), again)
        self.assertIn("\n\n<!-- note -->\nRequested by someone\n\nSummary\n", again)

    def test_the_runner_adds_the_link_to_the_body_as_it_is_now_not_as_the_poll_read_it(self):
        class StubGitHub:
            login = "kit-gatekeeper[bot]"

            def __init__(self):
                self.body = "Summary\n\n- Script the chore: applied: added after the poll read the PR\n"

            def find_comment(self, repo, number, marker, author=None):
                return None

            def upsert_comment(self, repo, number, marker, body):
                return 42

            def get_pr(self, repo, number):
                return {"number": number, "body": self.body, "head_sha": "head", "base": "main", "base_sha": "stale"}

            def update_pr(self, repo, number, title=None, body=None):
                self.body = body

        gh = StubGitHub()
        pr = {"number": 7, "body": "Summary\n", "base": "main"}
        runner.post_sign_off(gh, REPO, pr, {"sign_off": []}, "owner")
        self.assertTrue(gh.body.startswith(preflight.SIGN_OFF_LINK_MARKER), gh.body)
        self.assertIn("Script the chore: applied: added after the poll read the PR", gh.body)
        self.assertEqual(pr["body"], gh.body)
        record = {"sign_off": [], "pr_head": "head", "base": "first"}
        with patch.object(runner.rollout, "remote_ref", side_effect=["first", "next"]):
            runner.post_sign_off(gh, REPO, pr, record, "owner", results="First result")
            self.assertIn("First result", gh.body)
            runner.post_sign_off(gh, REPO, pr, record, "owner", results="First result")
        self.assertNotIn("First result", gh.body)
        self.assertIn("pending", gh.body)

    def test_kit_pr_keeps_the_link_on_top_and_the_summary_under_it(self):
        previous = preflight.with_sign_off_link("Add a helper\n\nsession: test:1\n", preflight.sign_off_url(REPO, 7, 42))
        body = prcmd.build_body("title", "", "session: test:2", [], [], previous)
        lines = body.splitlines()
        self.assertTrue(lines[0].startswith(preflight.SIGN_OFF_LINK_MARKER), body)
        self.assertEqual(lines[2], "Add a helper", body)


class AnswerPairsTest(unittest.TestCase):
    def test_pairs_are_checked_before_anything_is_posted(self):
        self.assertEqual(commands.answer_pairs(["1a2b3c4d", "fixed in  abc", "5e6f7a8b", "won't fix: API"]),
                         [("1a2b3c4d", "fixed in abc"), ("5e6f7a8b", "won't fix: API")])
        for words, why in ((["1a2b3c4d", "fixed", "5e6f7a8b"], "after every item id"), (["nothex12", "fixed"], "not an item id"),
                           (["1a2b3c4d", "defer:  "], "say why it can wait")):
            with self.assertRaises(errors.KitError) as raised:
                commands.answer_pairs(words)
            self.assertIn(why, str(raised.exception))


class AnswersCommentTest(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()

    def tearDown(self):
        self.sb.cleanup()

    def test_one_comment_per_call_with_the_sign_off_link_and_the_link_atop_the_pr(self):
        sb = self.sb
        sb.branch("helper")
        sb.commit({"app/util.py": "X = 1\n"}, "Add a helper")
        number = sb.open_pr("Add a helper")
        sb.fake("owner").add_comment(REPO, number, "Please call it helpers.py")
        sb.fake("owner").add_comment(REPO, number, "And add a docstring")
        sb.poll()
        gh = sb.fake("x")
        box = gh.find_comment(REPO, number, preflight.SIGN_OFF_MARKER)
        url = preflight.sign_off_url(REPO, number, box["id"])
        body = gh.get_pr(REPO, number)["body"]
        self.assertTrue(body.startswith(preflight.SIGN_OFF_LINK_MARKER + "**Owner:** [sign-off box](%s)" % url), body)
        self.assertEqual(body.splitlines()[2], "Add a helper", body)

        sb.kit_run(["pr", "--session", "test:session-1"], sb.agent, "agent")
        sb.poll()
        body = gh.get_pr(REPO, number)["body"]
        self.assertEqual(body.count(preflight.SIGN_OFF_LINK_MARKER), 1, body)
        self.assertEqual(body.splitlines()[2], "Add a helper", "kit pr keeps the summary under the link")

        to_fix = gh.find_comment(REPO, number, tofix.MARKER)["body"]
        owner_items = [line.split("`")[1] for line in to_fix.splitlines() if "**owner**" in line]
        self.assertEqual(len(owner_items), 2, to_fix)
        before = len(gh.list_comments(REPO, number))
        out = sb.kit_run(["answer", owner_items[0], "won't fix: the module is util", owner_items[1], "fixed in abc1234"],
                         sb.agent, "agent").stdout
        self.assertIn("in one comment", out)
        comments = gh.list_comments(REPO, number)
        self.assertEqual(len(comments), before + 1, "one comment for both answers")
        posted = comments[-1]["body"]
        self.assertEqual([m.group("id") for m in tofix.ANSWER.finditer(posted)], owner_items)
        self.assertTrue(posted.rstrip().endswith("[Sign-off box](%s)" % url), posted)

        sb.poll()
        to_fix = gh.find_comment(REPO, number, tofix.MARKER)["body"]
        self.assertIn("_answer: won't fix: the module is util_", to_fix)
        self.assertIn("_answer: fixed in abc1234_", to_fix)
        self.assertEqual(tofix.open_count(to_fix), 0)


if __name__ == "__main__":
    unittest.main()
