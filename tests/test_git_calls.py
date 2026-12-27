"""Every git call in src/kit goes through gitutil, however it is built: this reads the syntax tree, so a list or command line
kept in a variable or added to another list counts too. The forbid row in kit-settings gives the quick message for the usual
spelling. A list that starts with git counts wherever it stands, since a helper in another file may be what runs it; name such
a list for something else if it is not a command."""
import ast
import os
import unittest

import harness

SOURCE = os.path.join(harness.ROOT, "src", "kit")
STARTERS = ("subprocess", "os")
RUNNER_USERS_OWN_FETCH = ("OtherUser.prepare", "self._sudo")


def names_git(node: ast.AST) -> bool:
    """Whether a constant is the git program or a command line that starts with it."""
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and (
        node.value == "git" or node.value.endswith("/git") or node.value.startswith("git "))


def callee(node: ast.Call) -> str:
    if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
        return "%s.%s" % (node.func.value.id, node.func.attr)
    return ""


def variables_naming_git(tree: ast.AST):
    return {target.id for node in ast.walk(tree) if isinstance(node, ast.Assign) and any(names_git(part) for part in ast.walk(node.value))
            for target in node.targets if isinstance(target, ast.Name)}


def direct_git_calls(source: str):
    """(where, what is called) for each git call: where is Class.function, and what is empty for a list outside a call."""
    tree = ast.parse(source)
    variables, found = variables_naming_git(tree), set()

    def visit(node: ast.AST, where: str, called: str) -> None:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            where = (where + "." + node.name).lstrip(".")
        if isinstance(node, ast.Call):
            called = callee(node)
        in_starter = called.split(".")[0] in STARTERS
        if isinstance(node, (ast.List, ast.Tuple)) and node.elts and names_git(node.elts[0]):
            found.add((where, called))
        elif in_starter and (names_git(node) or (isinstance(node, ast.Name) and node.id in variables)):
            found.add((where, called))
        for child in ast.iter_child_nodes(node):
            visit(child, where, called)

    visit(tree, "", "")
    return found


class GitCallsTest(unittest.TestCase):
    def test_only_gitutil_and_the_runner_users_own_fetch_start_git(self):
        found = {}
        for name in sorted(os.listdir(SOURCE)):
            if name.endswith(".py") and name != "gitutil.py":
                with open(os.path.join(SOURCE, name), encoding="utf-8") as handle:
                    calls = direct_git_calls(handle.read())
                if calls:
                    found[name] = calls
        self.assertEqual(found, {"runas.py": {RUNNER_USERS_OWN_FETCH}}, "run git through kit.gitutil, so gitutil.as_user covers the call")

    def test_other_ways_to_build_the_call_are_found(self):
        for source in ('subprocess.run(["git", "log"])', 'args = ["git", "log"]\nsubprocess.run(args)', 'subprocess.Popen(("git", "log"))',
                       'subprocess.run(env + ["git"] + args)', 'os.system("git log")', 'subprocess.run("git log", shell=True)',
                       'cmd = "git log"\nsubprocess.run(cmd, shell=True)', 'tool = "git"\nsubprocess.run([tool, "log"])',
                       'subprocess.run(["sh", "-c", "git log"])', 'subprocess.run(["/usr/bin/git", "log"])', 'helper(["git", "log"])',
                       'subprocess.run(["sudo", "git", "log"])', 'subprocess.run(f"git log {ref}", shell=True)'):
            self.assertTrue(direct_git_calls(source), source)
        for source in ('gitutil.run(["log"])', 'print("git log failed")', 'names = ["gitutil", "git"]', 'cmd = "git log"\nprint(cmd)'):
            self.assertEqual(direct_git_calls(source), set(), source)

    def test_another_git_call_beside_the_runner_users_fetch_is_not_excused(self):
        source = "class OtherUser:\n    def prepare(self):\n        self._sudo(['git', 'fetch'])\n        subprocess.run(['git', 'log'])\n"
        self.assertEqual(direct_git_calls(source), {RUNNER_USERS_OWN_FETCH, ("OtherUser.prepare", "subprocess.run")})


if __name__ == "__main__":
    unittest.main()
