"""Done when for skip-review: a PR whose every changed file (the kit's bookkeeping left out) is under a `skip-review` row's
in= on the target gets no peer review, nothing from a reviewer holds it, and it merges on the Owner's approval; one file
outside, an owner-only file or a row the PR adds for itself means the usual review."""
import unittest

from harness import git
from test_doors_review import ReviewBase

from kit import marks, preflight, review, tofix
from kit.settings import load_text

ROWS = 'skip-review  in=experiments/,lab/*.md\nreviewer  t  run="true"  trusted=yes\n'


class SkipUnitTest(unittest.TestCase):

    def test_which_changes_skip_review(self):
        settings = load_text(ROWS)
        skip = lambda *paths: review.review_skip(settings, list(paths))
        self.assertEqual(skip("experiments/arm/a.FCStd", "changelog.d/pr-x.md", "docs/overview.d/mech--x.md", "docs/CHANGELOG.md"),
                         "experiments/")
        self.assertEqual(skip("experiments/a.md", "docs/overview/mech.md"), "", "the hand-written overview is reviewed")
        self.assertEqual(skip("experiments/a.md", "docs/backlog/x.md"), "", "deferred review findings are reviewed")
        self.assertEqual(skip("lab/old/notes.md"), "lab/*.md", "a * in a glob reaches into subfolders, as in every row")
        self.assertEqual(skip("lab/old/notes.txt"), "")
        self.assertEqual(skip("experiments/deep/er/a.md"), "experiments/", "a folder covers everything under it")
        self.assertEqual(skip("experiments/a.md", "lab/notes.md"), "experiments/, lab/*.md")
        self.assertEqual(skip("experiments/a.md", "src/main.py"), "", "one file outside the scope means a review")
        self.assertEqual(skip("changelog.d/pr-x.md", "docs/CODE_OVERVIEW.md"), "", "bookkeeping alone is not an experiment")
        self.assertEqual(skip("experiments/a.md", "kit-settings"), "", "owner-only files are always reviewed")
        self.assertEqual(skip("experiments/a.md", ".github/workflows/x.yml"), "")
        self.assertEqual(skip("experimentsX/a.md"), "")
        self.assertEqual(review.review_skip(load_text(""), ["experiments/a.md"]), "", "no rows, no skip")
        self.assertEqual(review.review_skip(load_text("skip-review  in=.\n"), ["experiments/a.md"]), "",
                         "a row the settings check refuses skips nothing")

    def test_settings_check_refuses_bad_rows(self):
        for row, said in (("skip-review\n", "needs in="), ("skip-review  in=.\n", "whole repo"), ("skip-review  in=**\n", "whole repo"),
                          ("skip-review  in=../x/\n", "inside the repo"), ("skip-review  in=/abs/\n", "inside the repo"),
                          ("skip-review  in=.github/\n", "owner-only"), ("skip-review  in=*.lock\n", "owner-only"),
                          ("skip-review  in=kit-settings\n", "owner-only")):
            problems = review.settings_problems(load_text(row))
            self.assertTrue(any(said in p for p in problems), (row, problems))
        self.assertEqual(review.settings_problems(load_text("skip-review  in=mechanical/experiments/\n")), [])

    def test_merge_rule_needs_no_review_for_a_skipped_pr(self):
        settings = load_text(ROWS)
        self.assertIn("no approving review", review.merge_problem([], "h", settings, []))
        changes = [{"tool": "t", "head": "h", "counts": True, "verdict": "changes"}]
        self.assertIn("asked for changes", review.merge_problem(changes, "h", settings, []))
        self.assertEqual(review.merge_problem([], "h", settings, [], skipped=True), "")
        self.assertEqual(review.merge_problem(changes, "h", settings, [], skipped=True), "")

    def test_the_peer_review_mark_is_not_used(self):
        found = marks.Evidence()
        found.reviewer_rows, found.review_skipped = 1, "experiments/"
        state, why = marks.review_verdict(found)
        self.assertEqual(state, preflight.NOT_USED)
        self.assertIn("skip-review experiments/", why)

    def test_the_comment_says_why_no_review_ran(self):
        text = review.render_skipped("experiments/")
        self.assertTrue(text.startswith(review.MARKER))
        self.assertIn("Not run: every changed file is under experiments/", text)
        self.assertIn("Owner's approval still apply", text)
        self.assertEqual(review.skipped_sign_off_line("experiments/"), "No peer review ran: every changed file is under skip-review experiments/")


class SkipSandboxTest(ReviewBase):
    def more_reviewers(self):
        return "skip-review  in=app/experiments/\n"

    def to_fix(self, number):
        return self.sb.fake("x").find_comment("org/app", number, tofix.MARKER)["body"]

    def test_an_experiment_pr_merges_with_no_review_and_others_are_reviewed(self):
        sb = self.sb
        self.trust_tools()
        self.reviewer_says(session="fresh-4", note="\\nBLOCKER: rename it", verdict="changes")
        number = self.pr({"app/experiments/arm/README.md": "# Arm try 1\n"}, "Add an arm experiment")
        result = sb.poll()
        self.assertEqual(result["checked"], [{"pr": number, "ok": True}], result)
        self.assertIn("Not run: every changed file is under app/experiments/", self.review_comment(number))
        self.assertNotIn("rename it", self.to_fix(number))
        self.assertEqual(tofix.open_count(self.to_fix(number)), 0)
        body = sb.fake("x").get_pr("org/app", number)["body"]
        self.assertIn("Peer review (fresh session): not used", body)
        sign_off = sb.fake("x").find_comment("org/app", number, preflight.SIGN_OFF_MARKER)["body"]
        self.assertIn("- No peer review ran: every changed file is under skip-review app/experiments/", sign_off)
        self.assertNotIn("Peer review: ", sign_off, "no round count when no review ran")
        self.assertNotIn(number, sb.poll()["merged"], "the Owner still approves")
        sb.approve(number)
        self.assertIn(number, sb.poll()["merged"])

        mixed = self.pr({"app/experiments/arm/b.md": "b\n", "app/util.py": "X = 1\n"}, "Add an experiment and a helper")
        sb.poll()
        self.assertIn("rename it", self.to_fix(mixed))
        sb.approve(mixed)
        self.assertNotIn(mixed, sb.poll()["merged"], "a file outside the scope gets the usual review and its blocker holds")

        git(["rm", "-q", "app/util.py"], sb.agent)
        git(["commit", "-qm", "Drop the helper"], sb.agent)
        sb.open_pr("Add an experiment and a helper")
        sb.poll()
        self.assertIn("Not run: every changed file is under app/experiments/", self.review_comment(mixed))
        self.assertNotIn("rename it", self.to_fix(mixed), "the blocker from the earlier head is dropped once the PR is in scope")
        self.assertEqual(tofix.open_count(self.to_fix(mixed)), 0)
        sb.approve(mixed)
        self.assertIn(mixed, sb.poll()["merged"])

    def test_a_pr_cannot_add_its_own_skip_row(self):
        sb = self.sb
        self.trust_tools()
        self.reviewer_says(session="fresh-5", note="\\nBLOCKER: no", verdict="changes")
        with open(sb.owner + "/kit-settings") as handle:
            settings = handle.read() + "skip-review  in=app/lab/\n"
        number = self.pr({"app/lab/a.md": "a\n", "kit-settings": settings}, "Skip review for lab")
        sb.poll()
        self.assertNotIn("Not run", self.review_comment(number))
        self.assertIn("**blocker**", self.to_fix(number))


if __name__ == "__main__":
    unittest.main()
