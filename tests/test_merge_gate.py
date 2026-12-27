"""The merge gate on the To fix list: an Owner item raised after the Owner's latest approval blocks until the Owner
ticks it; a trusted reviewer's blocker blocks until the Owner ticks it; an advice-only blocker never blocks."""
import json
import unittest

from test_doors_review import ReviewBase

from kit import tofix


def item(tag, trusted=False, ident="aaaaaaaa"):
    return {"id": ident, "tag": tag, "raised": "r", "text": "t", "answer": "", "trusted": trusted}


class MergeBlockersTest(unittest.TestCase):
    def test_owner_items_clear_only_with_a_tick(self):
        self.assertEqual(len(tofix.merge_blockers([item("owner")], {})), 1)
        self.assertEqual(tofix.merge_blockers([item("owner")], {"aaaaaaaa": True}), [])

    def test_an_owner_comment_after_the_approval_still_blocks_and_one_before_it_does_not(self):
        reviews = [{"id": 9, "user": "boss", "state": "APPROVED", "submitted_at": 100.0, "body": ""}]
        comments = [{"id": 1, "author": "boss", "body": "fine so far", "created_at": 50.0},
                    {"id": 2, "author": "boss", "body": "hold on, X is wrong", "created_at": 150.0}]
        items = tofix.collect({"pr_head": "h" * 40, "base": "b" * 40, "results": []}, [], comments, reviews, "boss", "agent")
        self.assertEqual([i["text"] for i in items if i["tag"] == "owner"], ["hold on, X is wrong"])
        self.assertEqual(len(tofix.merge_blockers(items, {})), 1)

    def test_trusted_blockers_clear_only_with_a_tick(self):
        self.assertEqual(len(tofix.merge_blockers([item("blocker", trusted=True)], {})), 1)
        self.assertEqual(tofix.merge_blockers([item("blocker", trusted=True)], {"aaaaaaaa": True}), [])

    def test_an_agent_answer_alone_does_not_release_a_trusted_blocker(self):
        answered = dict(item("blocker", trusted=True), answer="won't fix: by design")
        self.assertEqual(len(tofix.merge_blockers([answered], {})), 1)

    def test_advice_only_blockers_should_fix_notes_and_checks_do_not_block(self):
        items = [item("blocker"), item("should-fix", True, "b" * 8), item("note", True, "c" * 8), item("check", True, "d" * 8)]
        self.assertEqual(tofix.merge_blockers(items, {}), [])

    def test_the_list_says_which_items_block(self):
        text = tofix.render([item("blocker", trusted=True), item("note", ident="b" * 8)], {}, "h" * 40, 1, 3, False)
        self.assertIn("`aaaaaaaa` **blocker** (r): t — **blocks the merge**", text)
        self.assertNotIn("`bbbbbbbb` **note** (r): t — **blocks", text)


class MergeGateSandboxTest(ReviewBase):
    def test_an_untested_review_blocks_all_three_merge_paths_until_a_fresh_tested_verdict(self):
        sb = self.sb
        number = self.pr({"app/util.py": "X = 1\n"}, "Wait for a real review")
        sb.approve(number)
        self.assertIn("no finished peer review", sb.poll()["waiting"][0]["why"])
        actor = "kit-gatekeeper[bot]"
        command = ["runner", "merge-ready", "--repo", "org/app"]
        self.assertIn("no finished peer review", sb.kit_run(command, sb.dir, actor).stdout)
        manual = sb.kit_run(["merge", "--repo", "org/app", "--pr", str(number)], sb.dir, actor, check=False)
        self.assertNotEqual(manual.returncode, 0)
        self.assertIn("no finished peer review", manual.stderr)
        self.trust_tools("test")
        self.assertIn("no finished peer review", sb.kit_run(command, sb.dir, actor).stdout)
        sb.kit_run(["peer-review", "--repo", "org/app", "--pr", str(number), "--again"], sb.dir, actor)
        ready = json.loads(sb.kit_run(command, sb.dir, actor).stdout.splitlines()[-1])
        self.assertEqual(ready["merged"], [number])

    def to_fix(self, number):
        return self.sb.fake("x").find_comment("org/app", number, tofix.MARKER)

    def tick(self, number, ident):
        box = self.to_fix(number)
        self.sb.fake("owner").edit_comment(box["id"], box["body"].replace("- [ ] `%s`" % ident, "- [x] `%s`" % ident))

    def test_a_trusted_blocker_holds_an_approved_pr_until_the_owner_ticks_it(self):
        sb = self.sb
        self.trust_tools()
        self.reviewer_says(session="fresh-5", note="\\nBLOCKER: handle the empty case")
        number = self.pr({"app/util.py": "X = 1\n"}, "Add a helper")
        sb.poll()
        sb.approve(number)
        result = sb.poll()
        self.assertNotIn(number, result["merged"])
        self.assertIn("the To fix list still blocks the merge", json.dumps(result.get("waiting")))
        for line in self.to_fix(number)["body"].splitlines():
            if "**blocker**" in line:
                self.tick(number, line.split("`")[1])
        self.assertIn(number, sb.poll()["merged"])

    def test_an_owner_comment_is_cleared_by_the_owners_approval(self):
        sb = self.sb
        self.trust_tools()
        self.reviewer_says(session="fresh-6")
        number = self.pr({"app/util.py": "X = 1\n"}, "Add a helper")
        sb.poll()
        sb.fake("owner").add_comment("org/app", number, "Is X the right name?")
        result = sb.poll()
        self.assertNotIn(number, result["merged"])
        sb.approve(number)
        self.assertIn(number, sb.poll()["merged"])


if __name__ == "__main__":
    unittest.main()
