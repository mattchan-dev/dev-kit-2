"""Done when for skip-review: a PR whose every changed file (the kit's bookkeeping left out) is under a `skip-review` row's
in= on the target gets no peer review, nothing from a reviewer holds it, and it merges on the Owner's approval; one file
outside, an owner-only file or a row the PR adds for itself means the usual review."""
import os
import tempfile
import types
import unittest
from unittest import mock

from harness import git
from test_doors_review import ReviewBase

from kit import gitutil, marks, preflight, review, runner, tofix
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

    def test_a_scope_over_the_review_guide_is_refused_and_skips_nothing(self):
        settings = load_text("option  review-guide  docs/REVIEW.md\nskip-review  in=docs/\n")
        self.assertTrue(any("review guide" in p for p in review.settings_problems(settings)), review.settings_problems(settings))
        self.assertEqual(review.review_skip(settings, ["docs/REVIEW.md"]), "")
        self.assertEqual(review.review_skip(settings, ["docs/notes.md"]), "")

    def test_a_change_to_the_review_guide_is_reviewed_even_if_the_row_check_missed_it(self):
        settings = load_text("option  review-guide  docs/REVIEW.md\nskip-review  in=docs/\n")
        with mock.patch.object(review, "skip_scope_problem", return_value=""):
            self.assertEqual(review.review_skip(settings, ["docs/notes.md"]), "docs/", "the row counts once its check passes")
            self.assertEqual(review.review_skip(settings, ["docs/notes.md", "docs/REVIEW.md"]), "",
                             "a changed guide is refused when the PR is checked, like an owner-only file")

    def test_moving_or_deleting_a_file_outside_the_scope_is_reviewed(self):
        with tempfile.TemporaryDirectory() as repo:
            run = lambda *args: gitutil.out(["-c", "user.name=t", "-c", "user.email=t@example.invalid"] + list(args), cwd=repo)
            run("init", "-q", "-b", "main")
            for path in ("docs/guide.md", "app/old.py"):
                os.makedirs(os.path.join(repo, os.path.dirname(path)), exist_ok=True)
                with open(os.path.join(repo, path), "w") as handle:
                    handle.write("text that stays the same so git sees a rename\n" * 5)
            run("add", "-A")
            run("commit", "-qm", "base")
            run("checkout", "-qb", "pr")
            os.makedirs(os.path.join(repo, "experiments"))
            run("mv", "docs/guide.md", "experiments/guide.md")
            run("rm", "-q", "app/old.py")
            run("commit", "-qm", "move and delete")
            changed = gitutil.changed_paths("main", "pr", cwd=repo)
            with mock.patch.object(marks.nocomments, "find", return_value=[]):
                mark_sees = marks.from_git(repo, "main", "pr", load_text(ROWS)).review_skipped
        self.assertEqual(changed, ["app/old.py", "docs/guide.md", "experiments/guide.md"], "both names of a rename are listed")
        self.assertEqual(mark_sees, "", "the Peer review mark reads the same list, so a move into the scope is not marked as skipped")
        settings = load_text(ROWS)
        self.assertEqual(review.review_skip(settings, ["docs/guide.md", "experiments/guide.md"]), "", "a move into the scope")
        self.assertEqual(review.review_skip(settings, ["app/old.py", "experiments/a.md"]), "", "a deletion outside the scope")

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

    def test_with_no_reviewer_rows_the_mark_says_so_even_under_a_skip_row(self):
        found = marks.Evidence()
        found.reviewer_rows, found.review_skipped = 0, "experiments/"
        self.assertEqual(marks.review_verdict(found), ("skipped", marks.KIT + "main's kit-settings has no reviewer rows"))

    def test_the_comment_says_why_no_review_ran(self):
        text = review.render_skipped("experiments/")
        self.assertTrue(text.startswith(review.MARKER))
        self.assertIn("Not run: every changed file is under experiments/", text)
        self.assertIn("Owner's approval still apply", text)
        self.assertEqual(review.skipped_sign_off_line("experiments/"), "No peer review ran: every changed file is under skip-review experiments/")


class RequestUnitTest(unittest.TestCase):

    def test_only_the_owners_unedited_request_counts(self):
        ask = lambda **c: tofix.review_requested([dict({"author": "owner", "body": "request-review"}, **c)], "owner")
        self.assertTrue(ask())
        self.assertTrue(ask(body="  Request-Review  "))
        self.assertFalse(ask(author="agent"))
        self.assertFalse(ask(tampered=True))
        self.assertFalse(ask(body="please request-review"))
        self.assertFalse(tofix.review_requested([{"author": "owner", "body": "request-review"}], ""))

    def test_the_request_is_read_from_comments_the_caller_already_has(self):
        settings = load_text("role  owner  github=owner\n" + ROWS)
        ws = types.SimpleNamespace(gh=None, repo="org/app")
        record = {"ok": True, "review_skipped": "experiments/"}
        asked = [{"author": "owner", "body": "request-review"}]
        self.assertEqual(runner.with_review_request(ws, {"number": 1}, record, settings, asked), {"ok": True, "review_skipped": ""},
                         "the record carries nothing but the cleared scope")
        self.assertIs(runner.with_review_request(ws, {"number": 1}, record, settings, []), record)
        self.assertEqual(record["review_skipped"], "experiments/", "the stored record keeps the scope")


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

    def test_the_owner_can_ask_for_a_review_anyway(self):
        sb = self.sb
        self.trust_tools()
        self.reviewer_says(session="fresh-7", note="\\nBLOCKER: rename it", verdict="changes")
        number = self.pr({"app/experiments/arm/README.md": "# Arm try 2\n"}, "Add another arm experiment")
        sb.poll()
        self.assertIn("comment that says only `request-review`", self.review_comment(number))
        sb.fake("agent").add_comment("org/app", number, "request-review")
        sb.fake("owner").add_comment("org/app", number, "request-review please")
        sb.poll()
        self.assertIn("Not run", self.review_comment(number), "only the Owner's comment of exactly request-review counts")
        sb.fake("owner").add_comment("org/app", number, "request-review")
        sb.poll()
        comment = self.review_comment(number)
        self.assertNotIn("Not run", comment)
        self.assertIn("counts: trusted tool, fresh session", comment)
        body = self.to_fix(number)
        self.assertIn("rename it", body)
        self.assertNotIn("Owner comment): request-review\n", body + "\n", "the request is not a To fix item")
        self.assertIn("Peer review (fresh session): applied", sb.fake("x").get_pr("org/app", number)["body"])
        sb.approve(number)
        self.assertNotIn(number, sb.poll()["merged"], "the requested review's blocker holds the merge like any other")

    def test_the_rows_come_from_the_target_not_the_pr(self):
        sb = self.sb
        self.trust_tools()
        self.reviewer_says(session="fresh-6", note="\\nBLOCKER: no", verdict="changes")
        number = self.pr({"app/lab/a.md": "a\n"}, "Add a lab note")
        sb.poll()
        self.assertNotIn("Not run", self.review_comment(number), "app/lab/ has no skip-review row on the target yet")
        git(["pull", "-q", "origin", "main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
        with open(sb.owner + "/kit-settings", "a") as handle:
            handle.write("skip-review  in=app/lab/\n")
        git(["commit", "-qam", "owner-override: no review for app/lab/"], sb.owner)
        git(["push", "-q", "origin", "HEAD:main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
        sb.poll()
        self.assertIn("Not run: every changed file is under app/lab/", self.review_comment(number),
                      "once the target has the row, the same PR head skips review")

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
