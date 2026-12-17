"""Overview confirmations are per-branch notes the Runner folds at merge, so open PRs stop conflicting after each merge.

Done when: two PRs both change app/ and the overview; the first merges; the second still merges cleanly and the
Runner certifies it with no new push. A PR changing app/ with no note fails the overview check. A legacy PR with a fresh
fingerprint line still passes. A branch made before notes is moved onto them by `kit overview migrate`.
"""
import os
import tempfile
import unittest

from harness import ROOT, SandboxTest, git

from kit import generate, overview

AREA = """# app

covers: app/
fingerprint:

The app, one file per bullet.

- `a.py`: says a.

- `b.py`: says b.

- `main.py`: prints hello.
"""
FILES = {"docs/overview/app.md": AREA, "app/a.py": "print('a')\n", "app/b.py": "print('b')\n"}


def area_text(sb, ref: str = "main") -> str:
    return git(["show", "%s:docs/overview/app.md" % ref], sb.base)


def fingerprint_line(text: str) -> str:
    return next(line for line in text.split("\n") if line.startswith("fingerprint:"))


def describe(sb, path: str, old: str, new: str) -> None:
    full = os.path.join(sb.agent, "docs/overview/app.md")
    with open(full) as handle:
        text = handle.read()
    sb.write(sb.agent, "docs/overview/app.md", text.replace("- `%s`: %s" % (path, old), "- `%s`: %s" % (path, new)))


def change_and_confirm(sb, branch: str, path: str, word: str) -> None:
    sb.branch(branch)
    sb.commit({"app/" + path: "print('%s')\n" % word}, "Say %s" % word)
    describe(sb, path, "says %s." % path[0], "says %s." % word)
    sb.kit_run(["overview", "confirm", "app"], sb.agent, "agent")
    git(["add", "-A"], sb.agent)
    git(["commit", "-qm", "Describe %s" % word], sb.agent)


def two_pr_scenario(sb) -> dict:
    """Both PRs open before either merges; returns what the proof and the test look at."""
    change_and_confirm(sb, "one", "a.py", "alpha")
    first = sb.open_pr("Say alpha", confirm_overview=False)
    change_and_confirm(sb, "two", "b.py", "beta")
    second = sb.open_pr("Say beta", confirm_overview=False)
    head_before = sb.fake("x").get_pr("org/app", second)["head_sha"]
    polls = [sb.poll()]
    sb.approve(first)
    polls.append(sb.poll())
    sb.approve(second)
    polls.append(sb.poll())
    return {"first": first, "second": second, "head_before": head_before, "polls": polls,
            "head_after": sb.fake("x").get_pr("org/app", second)["head_sha"]}


class OverviewNotesTest(SandboxTest):
    extra_files = FILES

    def test_two_prs_that_both_change_the_overview_both_merge_without_a_new_push(self):
        sb = self.sb
        result = two_pr_scenario(sb)
        merged = [n for poll in result["polls"] for n in poll.get("merged", [])]
        self.assertEqual(merged, [result["first"], result["second"]], result["polls"])
        self.assertEqual(result["head_before"], result["head_after"], "the second PR needed no new push")
        text = area_text(sb)
        self.assertIn("- `a.py`: says alpha.", text)
        self.assertIn("- `b.py`: says beta.", text)
        self.assertEqual(fingerprint_line(text), "fingerprint: app/=" + git(["rev-parse", "main:app"], sb.base))
        self.assertIn("last-confirmed: two", text)
        self.assertEqual(git(["ls-tree", "-r", "--name-only", "main", generate.OVERVIEW_NOTES_DIR], sb.base), "")

    def test_a_pr_that_changes_app_without_a_note_fails_the_overview_check(self):
        sb = self.sb
        sb.branch("silent")
        sb.commit({"app/a.py": "print('quiet')\n"}, "Quiet a")
        number = sb.open_pr("Quiet a", confirm_overview=False)
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": False}])
        comment = sb.fake("x").find_comment("org/app", number, "<!-- kit:status -->")
        self.assertIn("FAIL **overview**", comment["body"])
        self.assertIn("kit overview confirm app", comment["body"])

    def test_a_stale_note_fails_until_the_author_confirms_again(self):
        sb = self.sb
        sb.branch("late-edit")
        sb.commit({"app/a.py": "print('first')\n"}, "First")
        sb.kit_run(["overview", "confirm", "app", "--no-change", "wording only"], sb.agent, "agent")
        git(["add", "-A"], sb.agent)
        git(["commit", "-qm", "note"], sb.agent)
        sb.commit({"app/a.py": "print('second')\n"}, "Second")
        stale = sb.kit_run(["check", "--level", "quick-check"], sb.agent, "agent", check=False).stdout
        self.assertIn("is not confirmed", stale)
        number = sb.open_pr("Second", confirm_overview=False)
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": False}], "kit pr never confirms code it was not told about")
        sb.kit_run(["overview", "confirm", "app", "--no-change", "still wording only"], sb.agent, "agent")
        git(["add", "-A"], sb.agent)
        git(["commit", "-qm", "note again"], sb.agent)
        sb.open_pr("Second", confirm_overview=False)
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": True}])

    def test_a_legacy_pr_with_a_fresh_fingerprint_line_still_passes(self):
        sb = self.sb
        sb.branch("legacy")
        sb.commit({"app/a.py": "print('old style')\n"}, "Old style")
        text = AREA.replace("fingerprint:", "fingerprint: app/=" + git(["rev-parse", "HEAD:app"], sb.agent))
        sb.commit({"docs/overview/app.md": text}, "Refresh overview fingerprint for app")
        number = sb.open_pr("Old style", confirm_overview=False)
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": True}])

    def test_migrate_moves_a_conflicting_legacy_branch_onto_notes(self):
        sb = self.sb
        sb.branch("legacy")
        sb.commit({"app/b.py": "print('old')\n"}, "Old b")
        describe(sb, "b.py", "says b.", "says old.")
        with open(os.path.join(sb.agent, "docs/overview/app.md")) as handle:
            text = handle.read().replace("fingerprint:", "fingerprint: app/=" + git(["rev-parse", "HEAD:app"], sb.agent))
        sb.commit({"docs/overview/app.md": text}, "Legacy fingerprint")
        legacy = sb.open_pr("Old b", confirm_overview=False)
        change_and_confirm(sb, "first", "a.py", "alpha")
        first = sb.open_pr("Say alpha", confirm_overview=False)
        sb.approve(first)
        self.assertIn(first, sb.poll().get("merged", []))
        self.assertEqual(sb.poll()["checked"], [{"pr": legacy, "ok": False}])
        self.assertIn("does not merge cleanly", sb.fake("x").find_comment("org/app", legacy, "<!-- kit:status -->")["body"])
        git(["checkout", "-q", "legacy"], sb.agent)
        out = sb.kit_run(["overview", "migrate"], sb.agent, "agent").stdout
        self.assertIn("kept your text edits", out)
        self.assertIn("wrote docs/overview.d/app--legacy.md", out)
        sb.open_pr("Old b", confirm_overview=False)
        sb.approve(legacy)
        self.assertIn(legacy, sb.poll().get("merged", []))
        text = area_text(sb)
        self.assertIn("- `a.py`: says alpha.", text)
        self.assertIn("- `b.py`: says old.", text)
        self.assertEqual(fingerprint_line(text), "fingerprint: app/=" + git(["rev-parse", "main:app"], sb.base))

    def test_migrate_writes_no_note_for_an_area_the_branch_never_confirmed(self):
        sb = self.sb
        sb.branch("unconfirmed")
        sb.commit({"app/b.py": "print('never described')\n"}, "Change b")
        proc = sb.kit_run(["overview", "migrate"], sb.agent, "agent", check=False)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("NOT CONFIRMED docs/overview/app.md", proc.stdout)
        self.assertFalse(os.path.exists(os.path.join(sb.agent, "docs/overview.d/app--unconfirmed.md")))

    def test_the_runner_checks_the_layout_only_of_area_text_the_pr_changed(self):
        sb = self.sb
        sb.branch("old-layout")
        old = AREA.replace("- `a.py`: says a.\n\n- `b.py`: says b.", "- `a.py` and `b.py`: say a and b.")
        sb.commit({"docs/overview/app.md": old}, "Old layout")
        sb.kit_run(["overview", "confirm", "app", "--no-change", "layout"], sb.agent, "agent")
        git(["add", "-A"], sb.agent)
        git(["commit", "-qm", "note"], sb.agent)
        number = sb.open_pr("Old layout", confirm_overview=False)
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": False}])
        self.assertIn("one file name in backticks", sb.fake("x").find_comment("org/app", number, "<!-- kit:status -->")["body"])


class OldLayoutOnMainTest(SandboxTest):
    extra_files = dict(FILES, **{"docs/overview/app.md": AREA.replace("- `a.py`: says a.\n\n- `b.py`: says b.", "- `a.py` and `b.py`: say a and b.")})

    def test_a_code_only_pr_passes_though_the_fold_rewrites_an_old_layout_area(self):
        sb = self.sb
        sb.branch("code-only")
        sb.commit({"app/a.py": "print('code only')\n"}, "Code only")
        sb.kit_run(["overview", "confirm", "app", "--no-change", "code only"], sb.agent, "agent")
        git(["add", "-A"], sb.agent)
        git(["commit", "-qm", "note"], sb.agent)
        number = sb.open_pr("Code only", confirm_overview=False)
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": True}])

class LayoutTest(unittest.TestCase):
    def test_sorted_one_file_bullets_with_blank_lines_pass(self):
        self.assertEqual(overview.layout_problems("x.md", AREA), [])

    def test_a_multi_file_bullet_is_flagged(self):
        problems = overview.layout_problems("x.md", "- `a.py` and `b.py`: both\n")
        self.assertIn("one file name in backticks", problems[0])

    def test_out_of_order_and_repeated_bullets_are_flagged(self):
        self.assertIn("out of order", overview.layout_problems("x.md", "- `b.py`: b\n\n- `a.py`: a\n")[0])
        self.assertIn("repeated", overview.layout_problems("x.md", "- `a.py`: a\n\n- `a.py`: again\n")[0])

    def test_neighbouring_bullets_need_a_blank_line(self):
        self.assertIn("blank line", overview.layout_problems("x.md", "- `a.py`: a\n- `b.py`: b\n")[0])

    def test_this_repos_own_area_files_follow_the_layout(self):
        folder = os.path.join(ROOT, generate.OVERVIEW_DIR)
        problems = []
        for name in sorted(os.listdir(folder)):
            with open(os.path.join(folder, name)) as handle:
                problems += overview.layout_problems(name, handle.read())
        self.assertEqual(problems, [])


class FoldTest(unittest.TestCase):
    def test_fold_writes_the_hash_at_the_tree_and_deletes_the_note_and_works_outside_git(self):
        for in_git in (True, False):
            with tempfile.TemporaryDirectory() as root:
                if in_git:
                    git(["init", "-q"], root)
                for path, text in dict(FILES, **{"app/main.py": "print('hello')\n",
                                                  "docs/overview.d/app--b.md": "area: app\nno-change: typo\n"}).items():
                    os.makedirs(os.path.dirname(os.path.join(root, path)), exist_ok=True)
                    with open(os.path.join(root, path), "w") as handle:
                        handle.write(text)
                changed = generate.generate(root)
                self.assertIn("docs/overview.d/app--b.md", changed)
                self.assertFalse(os.path.exists(os.path.join(root, "docs/overview.d/app--b.md")))
                with open(os.path.join(root, "docs/overview/app.md")) as handle:
                    text = handle.read()
                self.assertRegex(fingerprint_line(text), r"^fingerprint: app/=[0-9a-f]{40}$")
                self.assertIn("last-confirmed: b (no overview change: typo)", text)
                self.assertEqual(overview.layout_problems("app.md", text), [])


if __name__ == "__main__":
    unittest.main()
