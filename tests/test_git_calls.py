"""Guard Kit's literal Git argument lists, including lists stored in variables or joined with other arguments.
This tests the command style used in src/kit. It does not interpret shell scripts or evaluate dynamic Python."""
import ast
import os
import unittest
from pathlib import Path

import harness

SOURCE = Path(harness.ROOT) / "src" / "kit"
RUNNER_FETCH = ast.dump(ast.parse('self._sudo(env + ["git", "-c", "safe.directory=*"] + args)', mode="eval").body)


def git_commands(source: str, runner_module: bool = False):
    tree = ast.parse(source)
    runner_calls = set()
    for owner in tree.body:
        if not runner_module or not isinstance(owner, ast.ClassDef) or owner.name != "OtherUser":
            continue
        for method in owner.body:
            if not isinstance(method, ast.FunctionDef) or method.name != "prepare":
                continue
            for call in ast.walk(method):
                if isinstance(call, ast.Call) and ast.dump(call) == RUNNER_FETCH:
                    runner_calls.update(ast.walk(call))

    for node in ast.walk(tree):
        if not isinstance(node, (ast.List, ast.Tuple)) or not node.elts:
            continue
        first = node.elts[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, (str, bytes)):
            if os.path.basename(os.fsdecode(first.value)) == "git":
                yield node.lineno, node in runner_calls


class GitCallsTest(unittest.TestCase):
    def test_kit_uses_gitutil_except_for_the_runner_users_fetch(self):
        calls = []
        for path in sorted(SOURCE.rglob("*.py")):
            if path == SOURCE / "gitutil.py":
                continue
            relative = path.relative_to(SOURCE).as_posix()
            for line, runner_fetch in git_commands(path.read_text(encoding="utf-8"), relative == "runas.py"):
                calls.append("Runner fetch" if runner_fetch else "%s:%d" % (relative, line))
        self.assertEqual(calls, ["Runner fetch"], "Run Git through kit.gitutil so gitutil.as_user covers it")

    def test_literal_commands_are_distinct_from_data_arguments(self):
        for source in ('subprocess.run(["git", "status"])', 'args = ["git"] + args', 'helper(("/usr/bin/git", "log"))',
                       'subprocess.Popen([b"git", b"diff"])', 'cmd = ["git", "grep"]\nsubprocess.run(cmd)'):
            self.assertEqual(list(git_commands(source)), [(1, False)], source)
        self.assertEqual(list(git_commands('subprocess.run(["echo", "git"])')), [])

    def test_the_runner_exception_is_limited_to_one_specific_call(self):
        source = ('class OtherUser:\n    def prepare(self):\n'
                  '        self._sudo(env + ["git", "-c", "safe.directory=*"] + args)\n'
                  '        self._sudo(["git", "log"])\n')
        self.assertCountEqual(git_commands(source, True), [(3, True), (4, False)])
        self.assertCountEqual(git_commands(source), [(3, False), (4, False)])
