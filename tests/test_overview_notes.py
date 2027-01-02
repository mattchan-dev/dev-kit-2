"""Overview confirmations are per-branch notes the Runner folds at merge, so open PRs stop conflicting after each merge.

Done when: two PRs both change app/ and the overview; the first merges; the second still merges cleanly and the
Runner certifies it with no new push. A PR changing app/ with no note fails the overview check. A legacy PR with a fresh
fingerprint line still passes. A branch made before notes is moved onto them by `kit overview migrate`.
"""
import os
import random
import subprocess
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
        self.assertEqual(sb.poll()["checked"], [{"pr": legacy, "ok": False, "needs_update": True}])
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

    def test_a_branch_holding_a_fresh_note_passes_the_local_quick_check_and_keeps_its_note(self):
        sb = self.sb
        change_and_confirm(sb, "fresh", "a.py", "alpha")
        note = os.path.join(sb.agent, "docs/overview.d/app--fresh.md")
        self.assertTrue(os.path.exists(note))
        sb.kit_run(["generate"], sb.agent, "agent")
        self.assertTrue(os.path.exists(note), "a local `kit generate` never folds a branch's notes")
        proc = sb.kit_run(["check", "--level", "quick-check"], sb.agent, "agent", check=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(os.path.exists(note))
        self.assertEqual(git(["status", "--porcelain"], sb.agent), "")

    def test_a_note_for_an_area_that_does_not_exist_fails(self):
        sb = self.sb
        sb.branch("ghost")
        sb.commit({"docs/overview.d/ghost--ghost.md": "area: ghost\nno-change: typo\n"}, "Note for a missing area")
        proc = sb.kit_run(["check", "--level", "quick-check"], sb.agent, "agent", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("names area 'ghost', which has no file in docs/overview/", proc.stdout + proc.stderr)

    def test_migrate_saves_text_edits_it_cannot_fold_and_says_so(self):
        sb = self.sb
        sb.branch("legacy")
        sb.commit({"app/a.py": "print('old')\n"}, "Old a")
        describe(sb, "b.py", "says b.", "says old.")
        with open(os.path.join(sb.agent, "docs/overview/app.md")) as handle:
            text = handle.read().replace("fingerprint:", "fingerprint: app/=" + git(["rev-parse", "HEAD:app"], sb.agent))
        sb.commit({"docs/overview/app.md": text}, "Legacy fingerprint")
        change_and_confirm(sb, "first", "b.py", "beta")
        first = sb.open_pr("Say beta", confirm_overview=False)
        sb.approve(first)
        self.assertIn(first, sb.poll().get("merged", []))
        git(["checkout", "-q", "legacy"], sb.agent)
        proc = sb.kit_run(["overview", "migrate"], sb.agent, "agent", check=False)
        self.assertIn("COULD NOT FOLD docs/overview/app.md", proc.stdout, proc.stdout + proc.stderr)
        self.assertEqual(proc.returncode, 1)
        saved = os.path.join(git(["rev-parse", "--absolute-git-dir"], sb.agent), "kit-overview-migrate", "app.md.diff")
        with open(saved) as handle:
            self.assertIn("+- `b.py`: says old.", handle.read())
        with open(os.path.join(sb.agent, "docs/overview/app.md")) as handle:
            self.assertIn("- `b.py`: says beta.", handle.read(), "the file is main's until the author re-adds the edit")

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
        self.assertIn("sort", problems[0])
        self.assertIn("blank line", problems[0])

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


def tree_hash(root: str, path: str) -> str:
    """The git tree hash of root/path as the folder is now, from a scratch git store that never touches root's own."""
    with tempfile.TemporaryDirectory() as store:
        env = dict(os.environ, GIT_DIR=store, GIT_WORK_TREE=root, GIT_INDEX_FILE=os.path.join(store, "index"))
        run = lambda args: subprocess.run(["git"] + args, env=env, cwd=root, capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run(["git", "init", "-q", "--bare", store], capture_output=True, check=True)
        run(["add", "-A", "--", path])
        return run(["rev-parse", run(["write-tree"]) + ":" + path])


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
                generate.generate(root)
                self.assertTrue(os.path.exists(os.path.join(root, "docs/overview.d/app--b.md")), "no fold without fold_notes")
                changed = generate.generate(root, fold_notes=True)
                self.assertIn("docs/overview.d/app--b.md", changed)
                self.assertFalse(os.path.exists(os.path.join(root, "docs/overview.d/app--b.md")))
                with open(os.path.join(root, "docs/overview/app.md")) as handle:
                    text = handle.read()
                self.assertEqual(fingerprint_line(text), "fingerprint: app/=" + tree_hash(root, "app"))
                self.assertIn("last-confirmed: b (no overview change: typo)", text)
                self.assertEqual(overview.layout_problems("app.md", text), [])


class NotesPropertyTest(unittest.TestCase):
    """Round trips over generated names and values: paths with `=`, area names with `--`, and a fold run twice."""

    def setUp(self):
        self.rand = random.Random(31)

    def word(self, alphabet: str = "abc=-._/") -> str:
        return "".join(self.rand.choice(alphabet) for _ in range(self.rand.randint(1, 12)))

    def test_parse_prints_reads_back_what_format_prints_wrote(self):
        for _ in range(300):
            prints = {self.word(): "%040x" % self.rand.getrandbits(160) for _ in range(self.rand.randint(0, 4))}
            self.assertEqual(generate.parse_prints(generate.format_prints(prints)), prints)

    def test_a_note_reads_back_its_area_and_branch_whatever_dashes_they_hold(self):
        for _ in range(300):
            area, branch = self.word("ab-"), self.word("ab-")
            name = generate.overview_note_name(area, branch)
            note = generate.parse_overview_note(name, "area: %s\nno-change: x\n" % area)
            self.assertEqual(note["area"], area)
            self.assertEqual(note["branch"], generate.slug(branch, 80))

    def test_set_field_keeps_values_with_equals_and_adds_a_missing_field_once(self):
        for _ in range(200):
            value = self.word()
            text = generate.set_field(AREA, "last-confirmed", value, "fingerprint")
            self.assertEqual(text.count("last-confirmed:"), 1)
            self.assertIn(("last-confirmed: " + value).rstrip(), text.split("\n"))
            self.assertEqual(generate.set_field(text, "last-confirmed", value, "fingerprint"), text)

    def test_folding_twice_changes_nothing_the_second_time(self):
        with tempfile.TemporaryDirectory() as root:
            for path, text in dict(FILES, **{"docs/overview.d/app--x--y.md": "area: app\nno-change: a=b\n"}).items():
                os.makedirs(os.path.dirname(os.path.join(root, path)), exist_ok=True)
                with open(os.path.join(root, path), "w") as handle:
                    handle.write(text)
            generate.generate(root, fold_notes=True)
            with open(os.path.join(root, "docs/overview/app.md")) as handle:
                once = handle.read()
            self.assertIn("last-confirmed: x--y (no overview change: a=b)", once)
            self.assertEqual(generate.generate(root, fold_notes=True), [])
            with open(os.path.join(root, "docs/overview/app.md")) as handle:
                self.assertEqual(handle.read(), once)


if __name__ == "__main__":
    unittest.main()
