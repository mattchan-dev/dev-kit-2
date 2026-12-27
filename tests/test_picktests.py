import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from harness import ROOT, git

sys.path.insert(0, os.path.join(ROOT, "src"))

import run_tests
from kit import checks, errors, picktests
from kit.settings import Row, load_text

CODE = '''import os

LIMIT = 3


def plain(a):
    return a + LIMIT


@staticmethod
def decorated(
        a,
        b=LIMIT):
    total = a + b
    return total


class Box:
    def size(self):
        def inner():
            return 1
        return inner()
'''


def row(**opts: str) -> Row:
    return Row("check", ["unit"], dict({"run": "true", "pick": "trace"}, **opts), 1, "kit-settings")


class ScopeTest(unittest.TestCase):
    def setUp(self):
        self.found = picktests.scopes(CODE)

    def test_body_lines_belong_to_their_function_and_nested_functions_win(self):
        self.assertEqual(picktests.owner_of(self.found, 7), "plain")
        self.assertEqual(picktests.owner_of(self.found, 14), "decorated")
        self.assertEqual(picktests.owner_of(self.found, 21), "Box.size.inner")
        self.assertEqual(picktests.owner_of(self.found, 22), "Box.size")

    def test_decorators_signatures_and_module_lines_belong_to_the_scope_around_them(self):
        for line in (1, 3, 10, 11, 12, 13, 18):
            self.assertIsNone(picktests.owner_of(self.found, line), line)
        self.assertEqual(picktests.owner_of(self.found, 20), "Box.size")

    def test_a_traced_first_line_names_the_function_even_when_decorated(self):
        self.assertEqual(picktests.function_at(self.found, 10), "decorated")
        self.assertEqual(picktests.function_at(self.found, 20), "Box.size.inner")
        self.assertEqual(picktests.function_at(self.found, 6), "plain")

    def test_a_file_that_does_not_parse_has_no_scopes(self):
        self.assertIsNone(picktests.scopes("def broken(:\n"))


class RepoCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="kit-pick-")
        self.addCleanup(shutil.rmtree, self.root, True)
        git(["init", "-q", "-b", "main", self.root], self.root)
        self.write("app/code.py", CODE)
        self.write("app/other.py", "def other():\n    return 2\n")
        self.write("tests/test_code.py", "def test_x():\n    pass\n")
        self.write("data/table.csv", "a,b\n")
        self.write("docs/guide.md", "Guide\n")
        self.base = self.tree()

    def write(self, path: str, text: str) -> None:
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as handle:
            handle.write(text)

    def edit(self, path: str, old: str, new: str) -> None:
        with open(os.path.join(self.root, path)) as handle:
            text = handle.read()
        self.write(path, text.replace(old, new, 1))

    def tree(self) -> str:
        from kit import gitutil
        return gitutil.working_tree_hash(self.root)

    def edits(self, used=("app/code.py", "app/other.py", "data/table.csv", "tests/test_code.py"), pick_all=()):
        return picktests.edits_between(self.root, self.base, self.tree(), set(used), list(pick_all))


class EditsTest(RepoCase):
    def test_an_edit_inside_a_function_names_only_that_function(self):
        self.edit("app/code.py", "    total = a + b\n", "    total = b + a\n")
        edits = self.edits()
        self.assertEqual(edits.functions, {"app/code.py::decorated"})
        self.assertEqual(edits.files, set())
        self.assertEqual(edits.all_reason, "")

    def test_diff_noprefix_in_git_config_keeps_function_edits(self):
        git(["config", "diff.noprefix", "true"], self.root)
        self.edit("app/code.py", "    total = a + b\n", "    total = b + a\n")
        self.assertEqual((self.edits().functions, self.edits().files), ({"app/code.py::decorated"}, set()))

    def test_a_deleted_test_file_does_not_run_everything(self):
        os.remove(os.path.join(self.root, "tests/test_code.py"))
        self.assertEqual(self.edits().all_reason, "")

    def test_edits_outside_functions_name_the_whole_file(self):
        for old, new in (("LIMIT = 3", "LIMIT = 4"), ("        b=LIMIT):", "        b=1):"),
                         ("def other():\n    return 2\n", "def other():\n    return 2\n\n\nNEW = 1\n")):
            self.setUp()
            path = "app/other.py" if "other" in old else "app/code.py"
            self.edit(path, old, new)
            edits = self.edits()
            self.assertEqual(edits.files, {path}, old)
            self.assertEqual(edits.functions, set(), old)

    def test_a_line_added_in_the_middle_of_a_function_stays_in_it(self):
        self.edit("app/code.py", "    total = a + b\n", "    total = a + b\n    total += 0\n")
        self.assertEqual(self.edits().functions, {"app/code.py::decorated"})

    def test_a_file_no_test_used_names_nothing(self):
        self.write("docs/guide.md", "Guide, longer\n")
        edits = self.edits()
        self.assertEqual((edits.functions, edits.files, edits.all_reason), (set(), set(), ""))
        self.assertEqual(edits.paths, ["docs/guide.md"])

    def test_a_data_file_tests_opened_names_the_file(self):
        self.write("data/table.csv", "a,b,c\n")
        self.assertEqual(self.edits().files, {"data/table.csv"})

    def test_unsure_changes_run_everything(self):
        cases = [("kit-settings", "check x run=true\n", ()), ("app/__init__.py", "", ()), ("app/json.py", "X = 1\n", ()),
                 ("app/sitecustomize.py", "X = 1\n", ()), ("scripts/build.sh", "true\n", ("scripts/",))]
        for path, text, pick_all in cases:
            self.setUp()
            self.write(path, text)
            self.assertTrue(self.edits(pick_all=pick_all).all_reason, path)
        self.setUp()
        os.remove(os.path.join(self.root, "data/table.csv"))
        self.assertIn("deleted", self.edits().all_reason)

    def test_a_new_module_that_could_shadow_an_installed_one_says_so(self):
        self.write("app/json.py", "X = 1\n")
        self.assertIn("could shadow the module json", self.edits().all_reason)

    def test_a_new_module_nothing_names_picks_nothing(self):
        self.write("app/helpers_new.py", "def helper():\n    return 1\n")
        edits = self.edits()
        self.assertEqual((edits.all_reason, edits.namers, edits.modules), ("", set(), {"helpers_new"}))
        self.assertIn("new or deleted module helpers_new", edits.describe())

    def test_a_new_module_names_the_files_that_name_it(self):
        self.edit("app/other.py", "def other():\n", "def other():\n    import helpers_new\n")
        self.base = self.tree()
        self.write("app/helpers_new.py", "def helper():\n    return 1\n")
        edits = self.edits()
        self.assertEqual((edits.all_reason, edits.namers), ("", {"app/other.py"}))

    def test_a_deleted_module_names_itself_and_the_files_that_named_it(self):
        self.edit("app/code.py", "LIMIT = 3", "LIMIT = 3\nOTHER = 'other'")
        self.base = self.tree()
        os.remove(os.path.join(self.root, "app/other.py"))
        edits = self.edits()
        self.assertEqual((edits.all_reason, edits.namers), ("", {"app/other.py", "app/code.py"}))

    def test_a_removed_line_that_starts_with_dashes_is_not_a_file_header(self):
        diff = "\n".join(["diff --git a/app/code.py b/app/code.py", "index 1..2 100644", "--- a/app/code.py", "+++ b/app/code.py",
                          "@@ -3 +3 @@", "--- an old SQL comment", "+++ a new one", "@@ -9,2 +9 @@", "-x", "-y", "+z"])
        self.assertEqual(picktests.hunks(diff), {"app/code.py": [(3, 1, 3, 1), (9, 2, 9, 1)]})

    def test_module_level_code_added_in_a_hunk_that_starts_inside_a_function_names_the_whole_file(self):
        self.edit("app/code.py", "    return a + LIMIT\n", "    return LIMIT + a\n\n\nSTART = plain(0)\n")
        edits = self.edits()
        self.assertIn("app/code.py", edits.files)

    def test_a_new_test_file_does_not_run_everything(self):
        self.write("tests/test_new.py", "def test_y():\n    pass\n")
        self.assertEqual(self.edits().all_reason, "")

    def test_a_file_added_or_deleted_in_a_folder_tests_listed_names_the_folder(self):
        self.write("data/more.csv", "c\n")
        os.remove(os.path.join(self.root, "docs/guide.md"))
        edits = self.edits(used=("app/code.py", "data/", "./"))
        self.assertEqual((edits.folders, edits.all_reason), ({"data/"}, ""))


class TraceTest(RepoCase):
    def test_traced_names_become_repo_paths_and_functions(self):
        folder = tempfile.mkdtemp(prefix="kit-trace-")
        self.addCleanup(shutil.rmtree, folder, True)
        root = os.path.realpath(self.root)
        with open(os.path.join(folder, "1-1-1.trace"), "w") as handle:
            handle.write("\n".join(["T test_code.CodeTest.test_one", "R fail",
                                    "F /tmp/build/kit.pyz/app/code.py\t10",
                                    "F %s/app/code.py\t21" % root,
                                    "F /usr/lib/python3/os.py\t5",
                                    "M %s/app/other.py" % root,
                                    "O %s/data/table.csv" % root,
                                    "O /etc/hosts"]) + "\n")
        with open(os.path.join(folder, "2-1-1.trace"), "w") as handle:
            handle.write("T test_code.CodeTest.test_one\nF %s/app/code.py\t6\n" % root)
        tests, outcomes = picktests.read_traces(folder, picktests.Resolver(self.root, picktests.repo_files(self.root)))
        self.assertEqual(tests, {"test_code.CodeTest.test_one": {
            "app/code.py", "app/code.py::decorated", "app/code.py::Box.size.inner", "app/code.py::plain", "app/other.py",
            "data/table.csv"}})
        self.assertEqual(outcomes, {"test_code.CodeTest.test_one": "fail"})

    def test_a_test_file_is_tied_to_the_repo_modules_it_imports_even_when_loaded_earlier(self):
        self.write("tests/test_code.py", "import os\nfrom app.code import LIMIT\nfrom app import other\n\n\ndef test_x():\n"
                                         "    assert LIMIT == 3\n")
        folder = tempfile.mkdtemp(prefix="kit-trace-")
        self.addCleanup(shutil.rmtree, folder, True)
        with open(os.path.join(folder, "1.trace"), "w") as handle:
            handle.write("T test_code.test_x\nF %s/tests/test_code.py\t6\n" % os.path.realpath(self.root))
        tests, _ = picktests.read_traces(folder, picktests.Resolver(self.root, picktests.repo_files(self.root)))
        self.assertEqual(tests["test_code.test_x"], {"tests/test_code.py", "tests/test_code.py::test_x", "app/code.py", "app/other.py"})

    def test_a_listed_folder_inside_the_repo_becomes_a_folder_unit(self):
        folder = tempfile.mkdtemp(prefix="kit-trace-")
        self.addCleanup(shutil.rmtree, folder, True)
        root = os.path.realpath(self.root)
        with open(os.path.join(folder, "1.trace"), "w") as handle:
            handle.write("T test_code.test_x\nL %s/data\nL %s\nL /etc\n" % (root, root))
        tests, _ = picktests.read_traces(folder, picktests.Resolver(self.root, picktests.repo_files(self.root)))
        self.assertEqual(tests["test_code.test_x"], {"data/", "./"})

    def test_a_python_file_opened_as_text_is_a_read_unit(self):
        folder = tempfile.mkdtemp(prefix="kit-trace-")
        self.addCleanup(shutil.rmtree, folder, True)
        root = os.path.realpath(self.root)
        with open(os.path.join(folder, "1.trace"), "w") as handle:
            handle.write("T test_code.test_x\nO %s/app/other.py\nO %s/app/code.py\nM %s/app/code.py\n" % (root, root, root))
        tests, _ = picktests.read_traces(folder, picktests.Resolver(self.root, picktests.repo_files(self.root)))
        self.assertEqual(tests["test_code.test_x"], {"app/other.py#read", "app/code.py"})


class PickTest(RepoCase):
    def setUp(self):
        super().setUp()
        cache = tempfile.mkdtemp(prefix="kit-cache-")
        self.addCleanup(shutil.rmtree, cache, True)
        patcher = mock.patch.dict(os.environ, {"KIT_CACHE_DIR": os.path.join(cache, "checks")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.settings = load_text("suite guide folders=docs/ tests=test_docs\n")

    def save(self, tests, failed=(), tree=None):
        units, packed = picktests.pack({k: set(v) for k, v in tests.items()})
        picktests.save_map(picktests.map_path(self.root, row()), {
            "format": picktests.FORMAT, "signature": picktests.signature(row()), "tree": tree or self.base, "units": units,
            "tests": packed, "failed": list(failed)})

    def test_no_map_runs_everything_with_the_trace_hook(self):
        pick = picktests.prepare(self.root, row(), self.settings, self.tree())
        self.assertIsNone(pick.ids)
        self.assertEqual(pick.reason, "no picking map yet")
        self.assertTrue(os.path.isfile(os.path.join(pick.env["PYTHONPATH"].split(os.pathsep)[0], "kit_trace.py")))
        self.assertNotIn("KIT_PICK_FILE", pick.env)

    def test_picks_function_file_suite_and_failed_tests(self):
        self.save({"t.a": ["app/code.py", "app/code.py::plain"], "t.b": ["app/code.py", "app/code.py::decorated"],
                   "t.c": ["app/other.py", "app/other.py::other"], "test_docs.D.x": ["app/other.py"], "t.e": ["data/table.csv"]},
                  failed=["t.e"])
        self.edit("app/code.py", "    return a + LIMIT\n", "    return LIMIT + a\n")
        self.write("docs/guide.md", "Guide, longer\n")
        pick = picktests.prepare(self.root, row(), self.settings, self.tree())
        self.assertEqual(pick.ids, ["t.a", "t.e", "test_docs.D.x"])
        with open(pick.env["KIT_PICK_FILE"]) as handle:
            self.assertEqual(json.load(handle)["known"], ["t.a", "t.b", "t.c", "t.e", "test_docs.D.x"])
        self.assertIn("picked 3 of 5 tests for 1 edited function", pick.line())
        self.assertIn("1 test that failed before", pick.line())
        shutil.rmtree(pick.trace_dir)

    def test_a_new_module_picks_the_tests_that_touched_a_file_naming_it(self):
        self.edit("app/other.py", "def other():\n", "def other():\n    import helpers_new\n")
        self.base = self.tree()
        self.save({"t.a": ["app/code.py", "app/code.py::plain"], "t.c": ["app/other.py", "app/other.py::other"]})
        self.write("app/helpers_new.py", "def helper():\n    return 1\n")
        pick = picktests.prepare(self.root, row(), self.settings, self.tree())
        self.assertEqual(pick.ids, ["t.c"])
        self.assertIn("picked 1 of 2 tests for new or deleted module helpers_new", pick.line())
        shutil.rmtree(pick.trace_dir)

    def test_a_python_file_a_test_read_as_text_picks_it_for_any_edit(self):
        self.save({"t.read": ["app/code.py#read"], "t.ran": ["app/code.py", "app/code.py::decorated"]})
        self.edit("app/code.py", "    return a + LIMIT\n", "    return LIMIT + a\n")
        pick = picktests.prepare(self.root, row(), self.settings, self.tree())
        self.assertEqual(pick.ids, ["t.read"])
        shutil.rmtree(pick.trace_dir)

    def test_an_edit_inside_a_function_run_at_import_picks_every_test_tied_to_its_file(self):
        self.save({"t.first": ["app/code.py", "app/code.py::decorated@import"], "t.later": ["app/code.py"],
                   "t.other": ["app/other.py", "app/other.py::other"]})
        self.edit("app/code.py", "    total = a + b\n", "    total = b + a\n")
        pick = picktests.prepare(self.root, row(), self.settings, self.tree())
        self.assertEqual(pick.ids, ["t.first", "t.later"])
        shutil.rmtree(pick.trace_dir)

    def test_a_changed_row_or_a_lost_tree_runs_everything(self):
        self.save({"t.a": ["app/code.py"]})
        pick = picktests.prepare(self.root, row(run="other"), self.settings, self.tree())
        self.assertEqual((pick.ids, pick.reason), (None, "the check row or its test tools changed"))
        self.save({"t.a": ["app/code.py"]}, tree="0" * 40)
        self.assertIn("no longer has the tree", picktests.prepare(self.root, row(), self.settings, self.tree()).reason)

    def write_trace(self, pick, test_id, units_line, outcome="ok"):
        with open(os.path.join(pick.trace_dir, "%d.trace" % abs(hash(test_id))), "w") as handle:
            handle.write("T %s\nR %s\n%s\n" % (test_id, outcome, units_line))

    def test_a_pass_moves_the_base_and_a_failure_keeps_the_test_picked(self):
        root = os.path.realpath(self.root)
        tree = self.tree()
        pick = picktests.prepare(self.root, row(), self.settings, tree)
        self.write_trace(pick, "t.a", "F %s/app/code.py\t6" % root)
        self.write_trace(pick, "t.b", "M %s/app/other.py" % root, "fail")
        self.assertIn("1 failing test will run again", " ".join(picktests.finish(pick, False, tree)))
        data = picktests.load_map(pick.map_file)
        self.assertEqual((data["tree"], data["failed"]), (tree, ["t.b"]))
        again = picktests.prepare(self.root, row(), self.settings, tree)
        self.assertEqual(again.ids, ["t.b"])
        self.write_trace(again, "t.b", "M %s/app/other.py" % root)
        picktests.finish(again, True, tree)
        self.assertEqual(picktests.load_map(pick.map_file)["failed"], [])

    def test_a_tree_that_moved_during_a_picked_run_keeps_the_old_map_entries(self):
        root = os.path.realpath(self.root)
        self.save({"t.a": ["app/code.py", "app/code.py::plain"], "t.b": ["app/other.py"]})
        self.edit("app/code.py", "    return a + LIMIT\n", "    return LIMIT + a\n")
        pick = picktests.prepare(self.root, row(), self.settings, self.tree())
        self.assertEqual(pick.ids, ["t.a"])
        self.write_trace(pick, "t.a", "M %s/app/other.py" % root, "fail")
        self.assertIn("the working tree changed while the tests ran", " ".join(picktests.finish(pick, False, "another-tree")))
        data = picktests.load_map(pick.map_file)
        self.assertEqual(picktests.tests_of(data)["t.a"], {"app/code.py", "app/code.py::plain"})
        self.assertEqual(data["failed"], ["t.a"])

    def test_a_map_of_the_wrong_shape_is_ignored(self):
        path = os.path.join(self.root, "map.json")
        for bad in ({"format": picktests.FORMAT, "units": ["a.py"], "tests": {"t.a": ["0"]}},
                    {"format": picktests.FORMAT, "units": "a.py", "tests": {}},
                    {"format": picktests.FORMAT, "units": [], "tests": []}):
            with open(path, "w") as handle:
                json.dump(bad, handle)
            self.assertIsNone(picktests.load_map(path), bad)

    def test_a_git_diff_that_fails_runs_every_test(self):
        edits = picktests.edits_between(self.root, "0" * 40, self.tree(), set(), [])
        self.assertIn("git could not diff", edits.all_reason)

    def test_a_picked_test_the_runner_no_longer_has_leaves_the_map(self):
        root = os.path.realpath(self.root)
        self.save({"t.a": ["app/code.py"], "t.gone": ["app/code.py"]}, failed=["t.gone"])
        self.edit("app/code.py", "LIMIT = 3", "LIMIT = 4")
        tree = self.tree()
        pick = picktests.prepare(self.root, row(), self.settings, tree)
        self.assertEqual(pick.ids, ["t.a", "t.gone"])
        self.write_trace(pick, "t.a", "M %s/app/code.py" % root)
        picktests.finish(pick, True, tree)
        data = picktests.load_map(pick.map_file)
        self.assertEqual((sorted(data["tests"]), data["failed"], data["tree"]), (["t.a"], [], tree))

    def test_a_failure_another_check_saved_meanwhile_is_kept(self):
        root = os.path.realpath(self.root)
        tree = self.tree()
        self.save({"t.a": ["app/code.py"], "t.z": ["app/other.py"]})
        pick = picktests.prepare(self.root, row(), self.settings, tree)
        self.save({"t.a": ["app/code.py"], "t.z": ["app/other.py"]}, failed=["t.z"])
        self.write_trace(pick, "t.a", "M %s/app/code.py" % root)
        picktests.finish(pick, True, tree)
        self.assertEqual(picktests.load_map(pick.map_file)["failed"], ["t.z"])

    def test_a_run_with_no_traces_or_a_moving_tree_saves_no_map(self):
        tree = self.tree()
        pick = picktests.prepare(self.root, row(), self.settings, tree)
        self.assertIn("recorded no traces", " ".join(picktests.finish(pick, True, tree)))
        self.assertIsNone(picktests.load_map(pick.map_file))
        pick = picktests.prepare(self.root, row(), self.settings, tree)
        self.write_trace(pick, "t.a", "M %s/app/other.py" % os.path.realpath(self.root))
        self.assertIn("changed while the tests ran", " ".join(picktests.finish(pick, True, "other-tree")))
        self.assertIsNone(picktests.load_map(pick.map_file))

    def test_a_test_whose_process_never_wrote_its_trace_runs_until_one_run_traces_it(self):
        root = os.path.realpath(self.root)
        tree = self.tree()
        pick = picktests.prepare(self.root, row(), self.settings, tree)
        self.write_trace(pick, "t.a", "F %s/app/code.py\t6" % root)
        self.write_trace(pick, "t.b", "M %s/app/other.py" % root)
        with open(os.path.join(pick.trace_dir, "4242.open"), "w") as handle:
            handle.write("t.b\n")
        self.assertIn("never wrote its trace", " ".join(picktests.finish(pick, True, tree)))
        self.assertEqual(picktests.load_map(pick.map_file)["untraced"], ["t.b"])
        again = picktests.prepare(self.root, row(), self.settings, tree)
        self.assertEqual(again.ids, ["t.b"])
        self.assertIn("1 test whose processes were not all traced", again.line())
        self.write_trace(again, "t.b", "M %s/app/other.py" % root)
        picktests.finish(again, True, tree)
        self.assertEqual(picktests.load_map(pick.map_file)["untraced"], [])
        self.assertEqual(picktests.prepare(self.root, row(), self.settings, tree).ids, [])

    def quick(self):
        ctx = checks.Context(self.root, load_text('check unit run="true" pick=trace\n'), base=None)
        builtin = lambda n, c: checks.Result(n, True, [])
        return [r for r in checks.run_level("quick-check", ctx, builtin_runner=builtin, use_cache=True, pick=True) if r.name == "unit"][0]

    def test_the_check_cache_keeps_a_full_traced_pass_and_never_a_picked_one(self):
        from kit import checkcache
        self.save({"t.a": ["app/code.py", "app/code.py::plain"]})
        self.edit("app/code.py", "    return a + LIMIT\n", "    return LIMIT + a\n")
        entry = checkcache.key(checkcache.tree_hash(self.root), row())
        picked = self.quick()
        self.assertTrue(picked.ok)
        self.assertIn("picked 1 of 1 tests", picked.lines[0])
        self.assertIsNone(checkcache.load(entry))
        os.remove(picktests.map_path(self.root, row()))
        full = self.quick()
        self.assertIn("all tests: no picking map yet", full.lines[0])
        self.assertIsNotNone(checkcache.load(entry))
        self.assertTrue(self.quick().lines[0].startswith("cached:"))

    def test_a_hook_folder_kit_refuses_turns_picking_off_and_every_test_runs(self):
        with mock.patch.object(picktests, "picks_dir", side_effect=errors.KitError("/tmp/x could let another user swap it")):
            result = self.quick()
        self.assertTrue(result.ok)
        self.assertEqual(result.lines[0], "test picking off, every test runs: /tmp/x could let another user swap it")

    def test_a_hook_folder_kit_cannot_write_turns_picking_off_and_every_test_runs(self):
        with mock.patch.object(picktests, "picks_dir", side_effect=PermissionError("read-only cache")):
            result = self.quick()
        self.assertTrue(result.ok)
        self.assertEqual(result.lines[0], "test picking off, every test runs: read-only cache")

    def test_a_map_kit_cannot_save_is_a_note_not_a_crash(self):
        with mock.patch.object(picktests, "map_lock", side_effect=PermissionError("read-only map")):
            result = self.quick()
        self.assertTrue(result.ok)
        self.assertIn("picking map not saved: read-only map", result.lines)

    def test_a_pick_file_kit_cannot_write_leaves_no_trace_folder(self):
        self.save({"t.a": ["app/code.py", "app/code.py::plain"]})
        self.edit("app/code.py", "    return a + LIMIT\n", "    return LIMIT + a\n")
        real_open = open

        def failing_open(path, *args, **kwargs):
            if str(path).endswith("pick.json"):
                raise PermissionError("no room")
            return real_open(path, *args, **kwargs)
        with mock.patch("builtins.open", side_effect=failing_open):
            with self.assertRaises(PermissionError):
                picktests.prepare(self.root, row(), self.settings, self.tree())
        self.assertEqual([n for n in os.listdir(picktests.picks_dir()) if n.startswith("trace-")], [])

    def test_a_runner_that_raises_leaves_no_trace_folder(self):
        def broken(root, env=None):
            def run(r, queue, cap):
                raise RuntimeError("runner broke")
            return run
        with mock.patch.object(checks, "local_project_runner", side_effect=broken):
            with self.assertRaises(RuntimeError):
                self.quick()
        self.assertEqual([n for n in os.listdir(picktests.picks_dir()) if n.startswith("trace-")], [])


class HookTest(unittest.TestCase):
    """The real trace hook in child processes a test starts: how each way of ending leaves a trace or a marker."""

    def setUp(self):
        cache = tempfile.mkdtemp(prefix="kit-cache-")
        self.addCleanup(shutil.rmtree, cache, True)
        patcher = mock.patch.dict(os.environ, {"KIT_CACHE_DIR": os.path.join(cache, "checks")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.folder = tempfile.mkdtemp(prefix="kit-trace-")
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.script = os.path.join(self.folder, "child.py")
        self.env = dict(os.environ, KIT_TRACE_DIR=self.folder, KIT_TRACE_TEST="t.child",
                        PYTHONPATH=os.pathsep.join([picktests.hook_dir()] + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]))

    def child(self, ending):
        with open(self.script, "w") as handle:
            handle.write("import os, sys, time\n\n\ndef work():\n    return 1\n\n\nwork()\nprint('ready', flush=True)\n" + ending)
        return subprocess.Popen([sys.executable, self.script], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def traced_work(self):
        names = [n for n in os.listdir(self.folder) if n.endswith(".trace")]
        lines = []
        for name in names:
            with open(os.path.join(self.folder, name)) as handle:
                lines += handle.read().splitlines()
        return any(l.startswith("F ") and l.endswith("child.py\t4") for l in lines)

    def ended(self, ending, stop=None):
        proc = self.child(ending)
        self.assertEqual(proc.stdout.readline().strip(), "ready")
        if stop is not None:
            proc.send_signal(stop)
        _, err = proc.communicate(timeout=30)
        self.assertEqual(err, "")
        return proc.returncode

    def test_a_normal_exit_writes_the_trace_and_leaves_no_marker(self):
        self.assertEqual(self.ended(""), 0)
        self.assertTrue(self.traced_work())
        self.assertEqual(picktests.untraced(self.folder), set())

    def test_sigterm_writes_the_trace_and_still_ends_the_process_by_the_signal(self):
        self.assertEqual(self.ended("time.sleep(30)\n", signal.SIGTERM), -signal.SIGTERM)
        self.assertTrue(self.traced_work())
        self.assertEqual(picktests.untraced(self.folder), set())

    def test_exec_writes_the_trace_of_the_process_it_replaces(self):
        self.assertEqual(self.ended("os.execv(sys.executable, [sys.executable, '-c', 'pass'])\n"), 0)
        self.assertTrue(self.traced_work())
        self.assertEqual(picktests.untraced(self.folder), set())

    def test_sigkill_and_os_exit_leave_a_marker_naming_the_test(self):
        self.assertEqual(self.ended("time.sleep(30)\n", signal.SIGKILL), -signal.SIGKILL)
        self.assertEqual(picktests.untraced(self.folder), {"t.child"})
        for name in os.listdir(self.folder):
            if name.endswith(".open"):
                os.remove(os.path.join(self.folder, name))
        self.assertEqual(self.ended("os._exit(0)\n"), 0)
        self.assertEqual(picktests.untraced(self.folder), {"t.child"})

    def test_a_fork_based_multiprocessing_child_writes_its_trace_and_leaves_no_marker(self):
        with open(self.script, "w") as handle:
            handle.write("import multiprocessing\n\n\ndef work():\n    return 1\n\n\nif __name__ == '__main__':\n"
                         "    child = multiprocessing.get_context('fork').Process(target=work)\n    child.start()\n    child.join()\n"
                         "    print('ready', flush=True)\n")
        proc = subprocess.Popen([sys.executable, self.script], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = proc.communicate(timeout=60)
        self.assertEqual((proc.returncode, out.strip(), err), (0, "ready", ""))
        self.assertTrue(self.traced_work())
        self.assertEqual(picktests.untraced(self.folder), set())

    def test_a_python_child_started_without_the_trace_variables_keeps_its_test_picked(self):
        scrubbed = "import subprocess\nsubprocess.run([sys.executable, '-c', 'pass'], env={'PATH': os.environ.get('PATH', '')})\n"
        self.assertEqual(self.ended(scrubbed), 0)
        self.assertEqual(picktests.untraced(self.folder), {"t.child"})

    def test_a_python_child_whose_pythonpath_drops_the_hook_keeps_its_test_picked(self):
        dropped = "import subprocess\nsubprocess.run([sys.executable, '-c', 'pass'], env=dict(os.environ, PYTHONPATH='/nowhere'))\n"
        self.assertEqual(self.ended(dropped), 0)
        self.assertEqual(picktests.untraced(self.folder), {"t.child"})

    def test_python_started_through_a_shell_without_the_trace_variables_keeps_its_test_picked(self):
        shell = ("import subprocess\nsubprocess.run(['sh', '-c', sys.executable + ' -c pass'], "
                 "env={'PATH': os.environ.get('PATH', '')})\n")
        self.assertEqual(self.ended(shell), 0)
        self.assertEqual(picktests.untraced(self.folder), {"t.child"})

    def test_a_listed_folder_is_in_the_trace(self):
        listed = tempfile.mkdtemp(prefix="kit-listed-")
        self.addCleanup(shutil.rmtree, listed, True)
        self.assertEqual(self.ended("os.listdir(%r)\n" % listed), 0)
        lines = []
        for name in os.listdir(self.folder):
            if name.endswith(".trace"):
                with open(os.path.join(self.folder, name)) as handle:
                    lines += handle.read().splitlines()
        self.assertIn("L " + listed, lines)

    def test_paths_given_as_path_objects_or_bytes_are_in_the_trace(self):
        listed = tempfile.mkdtemp(prefix="kit-listed-")
        self.addCleanup(shutil.rmtree, listed, True)
        data = os.path.join(listed, "data.txt")
        with open(data, "w") as handle:
            handle.write("x")
        code = ("import pathlib\nlist(pathlib.Path(%r).iterdir())\npathlib.Path(%r).read_text()\nopen(%r, 'rb').close()\n"
                % (listed, data, data.encode()))
        self.assertEqual(self.ended(code), 0)
        lines = []
        for name in os.listdir(self.folder):
            if name.endswith(".trace"):
                with open(os.path.join(self.folder, name)) as handle:
                    lines += handle.read().splitlines()
        self.assertIn("L " + listed, lines)
        self.assertTrue(any(line.endswith(data) and not line.startswith("L ") for line in lines), lines)

    def test_a_python_child_that_inherits_an_environ_the_test_stripped_keeps_its_test_picked(self):
        stripped = ("import subprocess\nos.environ.pop('KIT_TRACE_DIR')\nos.environ['PYTHONPATH'] = '/nowhere'\n"
                    "subprocess.run([sys.executable, '-c', 'pass'])\n")
        self.assertEqual(self.ended(stripped), 0)
        self.assertEqual(picktests.untraced(self.folder), {"t.child"})
        self.assertTrue(self.traced_work())

    def test_a_python_child_with_the_trace_variables_or_a_program_that_is_not_python_is_fine(self):
        kept = ("import subprocess\nsubprocess.run([sys.executable, '-c', 'pass'], env=dict(os.environ))\n"
                "subprocess.run(['true'], env={'PATH': os.environ.get('PATH', '')})\n")
        self.assertEqual(self.ended(kept), 0)
        self.assertEqual(picktests.untraced(self.folder), set())

    def test_folders_the_import_system_lists_are_not_in_the_trace(self):
        package = tempfile.mkdtemp(prefix="kit-imported-")
        self.addCleanup(shutil.rmtree, package, True)
        with open(os.path.join(package, "imported_here.py"), "w") as handle:
            handle.write("VALUE = 1\n")
        self.assertEqual(self.ended("sys.path.insert(0, %r)\nimport imported_here\n" % package), 0)
        lines = []
        for name in os.listdir(self.folder):
            if name.endswith(".trace"):
                with open(os.path.join(self.folder, name)) as handle:
                    lines += handle.read().splitlines()
        self.assertNotIn("L " + package, lines)
        self.assertIn("M " + os.path.join(package, "imported_here.py"), lines)

    def test_a_python_file_read_as_text_is_in_the_trace_and_an_imported_one_is_not(self):
        package = tempfile.mkdtemp(prefix="kit-read-")
        self.addCleanup(shutil.rmtree, package, True)
        for name in ("read_me.py", "import_me.py"):
            with open(os.path.join(package, name), "w") as handle:
                handle.write("VALUE = 1\n")
        script = "sys.path.insert(0, %r)\nimport import_me\nopen(os.path.join(%r, 'read_me.py')).read()\n" % (package, package)
        self.assertEqual(self.ended(script), 0)
        lines = []
        for name in os.listdir(self.folder):
            if name.endswith(".trace"):
                with open(os.path.join(self.folder, name)) as handle:
                    lines += handle.read().splitlines()
        self.assertIn("O " + os.path.join(package, "read_me.py"), lines)
        self.assertNotIn("O " + os.path.join(package, "import_me.py"), lines)

    def test_a_script_named_on_a_child_command_line_is_in_the_trace(self):
        scripts = tempfile.mkdtemp(prefix="kit-scripts-")
        self.addCleanup(shutil.rmtree, scripts, True)
        run = ("listed.sh", "in_a_string.sh", "relative.sh", "quoted.sh", "with a space.sh", "escaped space.sh", "before_a_semicolon.sh", "after_many_words.sh")
        for name in run + ("never_run.sh",):
            with open(os.path.join(scripts, name), "w") as handle:
                handle.write("true\n")
        path = lambda name: os.path.join(scripts, name)
        script = ("import subprocess\nenv = dict(os.environ)\n"
                  "subprocess.run(['sh', %r], env=env, check=True)\n"
                  "subprocess.run('sh %s', shell=True, env=env, check=True)\n"
                  "subprocess.run(['sh', 'relative.sh'], cwd=%r, env=env, check=True)\n"
                  "subprocess.run(%r, shell=True, cwd=%r, env=env, check=True)\n"
                  "subprocess.run(['true', 'no-such-file.sh'], env=env, check=True)\n"
                  "subprocess.run('true ' + ' '.join(map(str, range(300))) + '; sh %s', shell=True, env=env, check=True)\n"
                  % (path("listed.sh"), path("in_a_string.sh"), scripts,
                     "sh 'quoted.sh' && sh \"with a space.sh\" && sh escaped\\ space.sh && sh before_a_semicolon.sh; true", scripts,
                     path("after_many_words.sh")))
        self.assertEqual(self.ended(script), 0)
        lines = []
        for name in os.listdir(self.folder):
            if name.endswith(".trace"):
                with open(os.path.join(self.folder, name)) as handle:
                    lines += handle.read().splitlines()
        for name in run:
            self.assertIn("O " + path(name), lines)
        self.assertNotIn("O " + path("never_run.sh"), lines)
        self.assertFalse([l for l in lines if l.endswith("no-such-file.sh")])
        self.assertEqual(picktests.untraced(self.folder), set())

    def test_a_function_run_while_a_module_is_imported_is_marked_as_import_time(self):
        package = tempfile.mkdtemp(prefix="kit-import-time-")
        self.addCleanup(shutil.rmtree, package, True)
        with open(os.path.join(package, "built_at_import.py"), "w") as handle:
            handle.write("def build():\n    return 1\n\n\ndef later():\n    return 2\n\n\nVALUE = build()\n")
        self.assertEqual(self.ended("sys.path.insert(0, %r)\nimport built_at_import\nbuilt_at_import.later()\n" % package), 0)
        lines = []
        for name in os.listdir(self.folder):
            if name.endswith(".trace"):
                with open(os.path.join(self.folder, name)) as handle:
                    lines += handle.read().splitlines()
        path = os.path.join(package, "built_at_import.py")
        self.assertIn("I %s\t1" % path, lines)
        self.assertNotIn("I %s\t5" % path, lines)
        self.assertIn("F %s\t5" % path, lines)

    def chosen_cache(self):
        chosen = tempfile.mkdtemp(prefix="kit-chosen-")
        self.addCleanup(shutil.rmtree, chosen, True)
        patcher = mock.patch.dict(os.environ, {"KIT_CACHE_DIR": chosen})
        patcher.start()
        self.addCleanup(patcher.stop)
        return chosen

    def assert_refused(self, folder):
        with self.assertRaises(errors.KitError) as caught:
            picktests.hook_dir()
        self.assertIn("%s could let another user swap the code" % os.path.realpath(folder), str(caught.exception))

    def test_the_hook_folder_lives_in_kit_cache_dir_and_kit_takes_away_write_access_for_others(self):
        chosen = self.chosen_cache()
        self.assertEqual(picktests.picks_dir(), os.path.join(chosen, "picks"))
        os.chmod(chosen, 0o777)
        os.chmod(os.path.join(chosen, "picks"), 0o777)
        changed = []
        picktests.hook_dir(changed)
        for folder in (chosen, os.path.join(chosen, "picks")):
            self.assertEqual(os.stat(folder).st_mode & 0o022, 0, folder)
        self.assertEqual(changed, [os.path.realpath(os.path.join(chosen, "picks"))])

    def test_a_umask_of_002_still_gives_a_hook_folder(self):
        chosen = self.chosen_cache()
        os.environ["KIT_CACHE_DIR"] = os.path.join(chosen, "made", "by", "kit")
        old = os.umask(0o002)
        try:
            folder = picktests.hook_dir()
        finally:
            os.umask(old)
        self.assertTrue(os.path.isfile(os.path.join(folder, "kit_trace.py")))

    def test_a_cache_folder_inside_a_folder_anyone_can_write_is_refused(self):
        chosen = self.chosen_cache()
        os.makedirs(os.path.join(chosen, "inner"))
        os.environ["KIT_CACHE_DIR"] = os.path.join(chosen, "inner")
        os.chmod(chosen, 0o777)
        self.assert_refused(chosen)

    def test_a_hook_folder_another_user_owns_is_refused(self):
        chosen = self.chosen_cache()
        picktests.hook_dir()
        with mock.patch("os.getuid", return_value=os.getuid() + 4242):
            self.assert_refused(os.path.join(chosen, "picks"))

    def test_a_changed_hook_changes_the_signature(self):
        before = picktests.signature(row())
        changed = picktests.hook_source("trace_hook.py") + "\n"
        with mock.patch.object(picktests, "hook_source", lambda name: changed if name == "trace_hook.py" else ""):
            self.assertNotEqual(picktests.signature(row()), before)


class WhoPicksTest(unittest.TestCase):
    def test_only_the_agent_picks_and_the_flag_or_variable_turns_it_off(self):
        env = {"PATH": os.environ.get("PATH", "")}
        with mock.patch("kit.checkcache._service_user", return_value=""):
            self.assertEqual(picktests.disabled_reason("agent", env=env), "")
            self.assertEqual(picktests.disabled_reason("agent", env=dict(env, KIT_NO_CACHE="1")), "")
            self.assertEqual(picktests.disabled_reason("agent", True, env), "--all-tests")
            self.assertEqual(picktests.disabled_reason("agent", env=dict(env, KIT_ALL_TESTS="1")), "KIT_ALL_TESTS")
            self.assertIn("runner", picktests.disabled_reason("runner", env=env))
            self.assertIn("CI", picktests.disabled_reason("agent", env=dict(env, CI="true")))

    def test_a_full_check_never_picks(self):
        settings = load_text('check unit run="true" pick=trace\n')
        ctx = checks.Context(tempfile.gettempdir(), settings, base=None)
        ran = []

        def runner(r, queue, cap):
            ran.append(r.name)
            from kit import queues
            return queues.RunResult(0, "ok\n", queue)
        with mock.patch.object(picktests, "prepare", side_effect=AssertionError("picked")), \
                mock.patch.object(checks, "local_project_runner", return_value=runner):
            results = checks.run_level("full-check", ctx, builtin_runner=lambda n, c: checks.Result(n, True, []), pick=True)
        self.assertEqual(ran, ["unit"])
        self.assertTrue(checks.verdict(results))

    def test_a_check_given_its_own_runner_never_picks(self):
        settings = load_text('check unit run="true" pick=trace\n')
        ctx = checks.Context(tempfile.gettempdir(), settings, base=None)
        ran = []

        def runner(r, queue, cap):
            ran.append(r.name)
            from kit import queues
            return queues.RunResult(0, "ok\n", queue)
        with mock.patch.object(picktests, "prepare", side_effect=AssertionError("picked")):
            checks.run_level("quick-check", ctx, project_runner=runner, builtin_runner=lambda n, c: checks.Result(n, True, []), pick=True)
        self.assertEqual(ran, ["unit"])


class RunnerPickTest(unittest.TestCase):
    def run_folder(self, pick):
        folder = tempfile.mkdtemp(prefix="kit-pickfile-")
        self.addCleanup(shutil.rmtree, folder, True)
        for name in ("a", "b", "new"):
            with open(os.path.join(folder, "test_%s.py" % name), "w") as handle:
                handle.write("import os\nimport unittest\n\n\nclass T(unittest.TestCase):\n    def test_it(self):\n"
                             "        self.assertNotIn('KIT_PICK_FILE', os.environ)\n")
        env = dict(os.environ)
        if pick is not None:
            env["KIT_PICK_FILE"] = os.path.join(folder, "pick.json")
            with open(env["KIT_PICK_FILE"], "w") as handle:
                json.dump(pick, handle)
        script = os.path.join(ROOT, "tests", "run_tests.py")
        return subprocess.run([sys.executable, script, "--folder", folder, "--workers", "1", "--times-file",
                               os.path.join(folder, "times.json")], env=env, capture_output=True, text=True, timeout=120)

    def test_the_runner_runs_picked_and_unknown_tests_and_hides_the_pick_from_them(self):
        done = self.run_folder({"run": ["test_a.T.test_it"], "known": ["test_a.T.test_it", "test_b.T.test_it"]})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("picked 2 of 3 tests (kit check)", done.stdout)
        self.assertIn("Ran 2 tests", done.stdout)

    def test_a_pick_of_no_tests_runs_none(self):
        done = self.run_folder({"run": [], "known": ["test_a.T.test_it", "test_b.T.test_it", "test_new.T.test_it"]})
        self.assertEqual((done.returncode, done.stdout.strip().splitlines()[-1]), (0, "Ran 0 tests: OK"))

    def test_no_pick_file_or_a_broken_one_runs_everything(self):
        self.assertIsNone(run_tests.read_pick(""))
        self.assertIsNone(run_tests.read_pick(os.path.join(tempfile.gettempdir(), "missing-kit-pick.json")))
        self.assertIn("Ran 3 tests", self.run_folder(None).stdout)
