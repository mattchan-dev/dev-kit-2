"""Every git call in src/kit goes through gitutil, however it is spelled: this reads the syntax tree, so a list kept in a
variable or added to another list counts too. The forbid row in kit-settings gives the quick message for the usual spelling."""
import ast
import os
import unittest

import harness

SOURCE = os.path.join(harness.ROOT, "src", "kit")
STARTERS = ("subprocess", "os")


def is_git_word(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and (node.value == "git" or node.value.endswith("/git"))


def is_git_line(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("git ")


def starts_a_process(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
            and node.func.value.id in STARTERS)


def direct_git_calls(source: str):
    """Line numbers of argument lists that start with git, and of git command lines handed to subprocess or os."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.List, ast.Tuple)) and node.elts and is_git_word(node.elts[0]):
            found.add(node.lineno)
        elif starts_a_process(node):
            found.update(part.lineno for arg in node.args for part in ast.walk(arg) if is_git_word(part) or is_git_line(part))
    return sorted(found)


class GitCallsTest(unittest.TestCase):
    def test_only_gitutil_and_the_runner_users_own_fetch_start_git(self):
        found = {}
        for name in sorted(os.listdir(SOURCE)):
            if name.endswith(".py"):
                with open(os.path.join(SOURCE, name), encoding="utf-8") as handle:
                    calls = direct_git_calls(handle.read())
                if calls:
                    found[name] = len(calls)
        self.assertEqual(set(found), {"gitutil.py", "runas.py"}, "run git through kit.gitutil, so gitutil.as_user covers the call")
        self.assertEqual(found["runas.py"], 1)

    def test_other_spellings_are_found(self):
        for source in ('subprocess.run(["git", "log"])', 'args = ["git", "log"]\nsubprocess.run(args)', 'subprocess.Popen(("git", "log"))',
                       'subprocess.run(env + ["git"] + args)', 'os.system("git log")', 'subprocess.run("git log", shell=True)',
                       'subprocess.run(["sh", "-c", "git log"])', 'subprocess.run(["/usr/bin/git", "log"])',
                       'subprocess.run(["sudo", "git", "log"])', 'subprocess.run(f"git log {ref}", shell=True)'):
            self.assertEqual(len(direct_git_calls(source)), 1, source)
        for source in ('gitutil.run(["log"])', 'print("git log failed")', 'names = ["gitutil", "git"]'):
            self.assertEqual(direct_git_calls(source), [], source)


if __name__ == "__main__":
    unittest.main()
