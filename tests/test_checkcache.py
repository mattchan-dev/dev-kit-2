import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

from harness import KIT_USERS, ROOT, Sandbox, fake_os_users, git

sys.path.insert(0, os.path.join(ROOT, "src"))

from kit import checkcache
from kit.settings import Row


def row(name: str = "unit", **opts: str) -> Row:
    return Row("check", [name], dict({"run": "sh tests/run.sh"}, **opts), 1, "kit-settings")


class KeyTest(unittest.TestCase):
    def test_the_key_follows_the_tree_the_row_the_path_and_kit_variables(self):
        env = {"PATH": os.environ.get("PATH", ""), "HOME": "/tmp"}
        base = checkcache.key("tree-a", row(), env)
        self.assertEqual(base, checkcache.key("tree-a", row(), env))
        self.assertNotEqual(base, checkcache.key("tree-b", row(), env))
        self.assertNotEqual(base, checkcache.key("tree-a", row(run="sh tests/other.sh"), env))
        self.assertNotEqual(base, checkcache.key("tree-a", row(queue="heavy"), env))
        self.assertNotEqual(base, checkcache.key("tree-a", row(), dict(env, PATH="/usr/bin")))
        self.assertNotEqual(base, checkcache.key("tree-a", row(), dict(env, KIT_FLAVOUR="x")))
        for name in ("PYTHONPATH", "VIRTUAL_ENV", "NODE_PATH", "GOFLAGS", "LD_LIBRARY_PATH", "LANG"):
            self.assertNotEqual(base, checkcache.key("tree-a", row(), dict(env, **{name: "x"})), name)
        self.assertEqual(base, checkcache.key("tree-a", row(), dict(env, TERM_SESSION_ID="x")))

    def test_queue_slot_and_cache_variables_do_not_change_the_key(self):
        env = {"PATH": os.environ.get("PATH", "")}
        base = checkcache.key("tree-a", row(), env)
        for name in checkcache.IGNORED_ENV:
            self.assertEqual(base, checkcache.key("tree-a", row(), dict(env, **{name: "1"})), name)

    def test_tools_the_command_names_are_part_of_the_key(self):
        signs = checkcache.tool_signs("cd tests && python3 -m unittest", {"PATH": os.environ.get("PATH", "")})
        self.assertIn("/bin/sh", signs)
        self.assertIn("python3", signs)
        self.assertNotIn("tests", signs)

    def test_the_kit_code_is_hashed_once_per_process(self):
        checkcache.kit_code_hash.cache_clear()
        with mock.patch("builtins.open", wraps=open) as opened:
            first = checkcache.kit_code_hash()
            count = opened.call_count
            self.assertEqual(checkcache.kit_code_hash(), first)
            self.assertEqual(opened.call_count, count)

    def test_who_never_uses_the_cache(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, fake_os_users(folder)):
            self.assertEqual(checkcache.disabled_reason("agent", env={}), "")
        self.assertIn("--no-cache", checkcache.disabled_reason("agent", no_cache=True, env={}))
        self.assertIn("KIT_NO_CACHE", checkcache.disabled_reason("agent", env={"KIT_NO_CACHE": "1"}))
        self.assertIn("runner", checkcache.disabled_reason("runner", env={}))
        self.assertIn("scheduler", checkcache.disabled_reason("scheduler", env={}))
        self.assertIn("CI", checkcache.disabled_reason("agent", env={"CI": "true"}))
        self.assertIn("CI", checkcache.disabled_reason("agent", env={"GITHUB_ACTIONS": "true"}))

    def test_the_runner_hosts_users_never_use_the_cache(self):
        for name in KIT_USERS.values():
            with mock.patch.object(checkcache.osusers, "name_of", return_value=name):
                self.assertIn("Runner host", checkcache.disabled_reason("agent", env={}), name)

    def test_users_the_host_config_renames_never_use_the_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            config = os.path.join(folder, "host")
            with open(config, "w") as handle:
                handle.write("users runner=build-bot gatekeeper=merge-bot reviewer=review-bot\n")
            with mock.patch.dict(os.environ, {"KIT_HOST_CONFIG": config}):
                for name in ("build-bot", "merge-bot", "review-bot", "kit-runner"):
                    with mock.patch.object(checkcache.osusers, "name_of", return_value=name):
                        self.assertIn("Runner host", checkcache.disabled_reason("agent", env={}), name)
                with mock.patch.object(checkcache.osusers, "name_of", return_value="matt"):
                    self.assertEqual(checkcache.disabled_reason("agent", env={}), "")

    def test_a_row_can_opt_out(self):
        self.assertTrue(checkcache.cacheable(row()))
        self.assertFalse(checkcache.cacheable(row(cache="no")))


class CacheSandboxTest(unittest.TestCase):
    def setUp(self) -> None:
        self.sb = Sandbox(extra_settings=(
            'check counted run="sh counted.sh" queue=standard\n'
            'check fragile run="sh fragile.sh" queue=standard\n'
            'check writer run="sh writer.sh" queue=standard\n'
            'check optout run="sh optout.sh" queue=standard cache=no\n'
            'check maker run="sh maker.sh" queue=standard cache=no\n'
            'check later run="sh later.sh" queue=standard\n'
            'level lv-counted checks=counted queue=standard trigger=any\n'
            'level lv-fragile checks=fragile queue=standard trigger=any\n'
            'level lv-writer checks=writer queue=standard trigger=any\n'
            'level lv-optout checks=optout queue=standard trigger=any\n'
            'level lv-mixed checks=counted,maker,later queue=standard trigger=any\n'))
        self.cache = os.path.join(self.sb.dir, "cache")
        self.os_users = fake_os_users(self.sb.dir)
        self.log = os.path.join(self.sb.dir, "runs.log")
        for name in ("counted", "fragile", "writer", "optout", "maker", "later"):
            self.sb.write(self.sb.agent, name + ".sh", "echo %s >> %s\n" % (name, self.log))
        with open(os.path.join(self.sb.agent, "fragile.sh"), "a") as handle:
            handle.write("test -f pass-me\n")
        with open(os.path.join(self.sb.agent, "writer.sh"), "a") as handle:
            handle.write("date >> written.txt\n")
        with open(os.path.join(self.sb.agent, "maker.sh"), "a") as handle:
            handle.write("echo made > made.txt\n")
        self.sb.write(self.sb.agent, ".gitignore", "ignored.txt\n")
        self.sb.branch("work")

    def tearDown(self) -> None:
        self.sb.cleanup()

    def check(self, level: str, *extra: str, **env: str):
        env.setdefault("KIT_CACHE_DIR", self.cache)
        env = dict(self.os_users, **env)
        return self.sb.kit_run(["check", "--level", level] + list(extra), self.sb.agent, "agent", check=False, **env)

    def runs(self, name: str) -> int:
        if not os.path.isfile(self.log):
            return 0
        with open(self.log) as handle:
            return handle.read().split().count(name)

    def test_a_pass_on_the_same_tree_is_reused_and_any_edit_runs_fresh(self):
        first = self.check("lv-counted")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        second = self.check("lv-counted")
        self.assertEqual(second.returncode, 0, second.stdout)
        self.assertIn("cached: passed on this exact tree", second.stdout)
        self.assertEqual(self.runs("counted"), 1)
        self.sb.write(self.sb.agent, "app/main.py", "print('changed')\n")
        third = self.check("lv-counted")
        self.assertNotIn("cached:", third.stdout)
        self.assertEqual(self.runs("counted"), 2)
        self.sb.write(self.sb.agent, "notes/new.txt", "untracked\n")
        self.check("lv-counted")
        self.assertEqual(self.runs("counted"), 3)
        self.sb.write(self.sb.agent, "ignored.txt", "ignored\n")
        self.check("lv-counted")
        self.assertEqual(self.runs("counted"), 3)

    def test_a_mode_change_runs_fresh(self):
        self.check("lv-counted")
        path = os.path.join(self.sb.agent, "app/main.py")
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        self.check("lv-counted")
        self.assertEqual(self.runs("counted"), 2)

    def test_no_cache_flag_and_variable_run_fresh(self):
        self.check("lv-counted")
        self.assertIn("check cache off: --no-cache", self.check("lv-counted", "--no-cache").stdout)
        self.assertIn("check cache off: KIT_NO_CACHE", self.check("lv-counted", KIT_NO_CACHE="1").stdout)
        self.assertEqual(self.runs("counted"), 3)
        self.assertNotIn("check cache off", self.check("lv-counted").stdout)

    def test_ci_never_uses_the_cache(self):
        self.check("lv-counted")
        self.check("lv-counted", CI="true")
        self.check("lv-counted", GITHUB_ACTIONS="true")
        self.assertEqual(self.runs("counted"), 3)

    def test_a_failure_is_never_saved(self):
        self.assertEqual(self.check("lv-fragile").returncode, 1)
        self.assertEqual(self.check("lv-fragile").returncode, 1)
        self.assertEqual(self.runs("fragile"), 2)

    def test_a_check_that_changes_the_tree_is_not_saved(self):
        out = self.check("lv-writer")
        self.assertIn("not cached: the working tree changed while this check ran", out.stdout)
        self.check("lv-writer")
        self.assertEqual(self.runs("writer"), 2)

    def test_a_check_after_one_that_wrote_files_is_keyed_on_the_new_tree(self):
        first = self.check("lv-mixed")
        self.assertNotIn("not cached", first.stdout)
        second = self.check("lv-mixed")
        self.assertIn("cached: passed on this exact tree", second.stdout)
        self.assertEqual((self.runs("maker"), self.runs("later")), (2, 1))

    def test_a_row_with_cache_no_always_runs(self):
        self.check("lv-optout")
        self.check("lv-optout")
        self.assertEqual(self.runs("optout"), 2)

    def test_a_corrupt_entry_runs_fresh_and_the_folder_is_private(self):
        self.check("lv-counted")
        self.assertEqual(stat.S_IMODE(os.stat(self.cache).st_mode), 0o700)
        for name in os.listdir(self.cache):
            with open(os.path.join(self.cache, name), "w") as handle:
                handle.write("{not json")
        out = self.check("lv-counted")
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertEqual(self.runs("counted"), 2)
        self.check("lv-counted")
        self.assertEqual(self.runs("counted"), 2)

    def test_the_real_index_is_untouched(self):
        self.sb.write(self.sb.agent, "notes/new.txt", "untracked\n")
        self.check("lv-counted")
        status = git(["status", "--porcelain"], self.sb.agent)
        self.assertIn("?? notes/", status)
        self.assertNotIn("A  notes/new.txt", status)
        self.assertEqual([n for n in os.listdir(os.path.join(self.sb.agent, ".git")) if n.startswith("kit-index-")], [])


if __name__ == "__main__":
    unittest.main()
