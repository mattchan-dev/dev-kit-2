"""Every git call in src/kit goes through gitutil: this reads the syntax tree, so a list or command line kept in a variable,
added to another list, or run by a function imported from subprocess or os counts too. The forbid row in kit-settings gives
the quick message for the usual spelling. A list that starts with git counts wherever it stands, since a helper in another
file may be what runs it. A command put together at run time from other text is out of its reach."""
import ast
import os
import re
import unittest
from pathlib import Path

import harness

SOURCE = os.path.join(harness.ROOT, "src", "kit")
STARTERS = ("subprocess", "os")
RUNNER_USERS_OWN_FETCH = ("OtherUser.prepare", "self._sudo", "git -c safe.directory=*")


GIT_WORD = re.compile(r"""(?:^|[\s/;&|(`'"])git(?:$|[\s;&|)`'"])""")


def mentions_git(node: ast.AST) -> bool:
    """Whether a constant holds the word git, as a program or anywhere in a shell command line."""
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and bool(GIT_WORD.search(node.value))


def is_git_program(node: ast.AST) -> bool:
    return mentions_git(node) and node.value.split()[0].rsplit("/", 1)[-1] == "git"


def imported_names(tree: ast.AST):
    """{the name this file uses: the full name} for what it imports from subprocess and os, or imports them as."""
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update({alias.asname or alias.name: alias.name for alias in node.names if alias.name in STARTERS})
        elif isinstance(node, ast.ImportFrom) and node.module in STARTERS:
            names.update({alias.asname or alias.name: "%s.%s" % (node.module, alias.name) for alias in node.names})
    return names


def callee(node: ast.Call, imported) -> str:
    if isinstance(node.func, ast.Name):
        return imported.get(node.func.id, node.func.id)
    if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
        return "%s.%s" % (imported.get(node.func.value.id, node.func.value.id), node.func.attr)
    return ""


def starts_a_process(called: str) -> bool:
    return called.startswith("subprocess.") or bool(re.fullmatch(r"os\.(system|popen|exec\w+|spawn\w+|posix_spawnp?)", called))


def variables_naming_git(scope: ast.AST):
    """The names this module or function gives a value that mentions git, leaving out the functions inside it."""
    found, waiting = set(), list(ast.iter_child_nodes(scope))
    while waiting:
        node = waiting.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            if any(mentions_git(part) for part in ast.walk(node.value)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                found.update(target.id for target in targets if isinstance(target, ast.Name))
        waiting.extend(ast.iter_child_nodes(node))
    return found


def direct_git_calls(source: str):
    """(where, what is called, the words known) for each git call: where is Class.function, and what is called is empty for
    a list outside a call."""
    tree = ast.parse(source)
    imported, found = imported_names(tree), []

    def visit(node: ast.AST, where: str, called: str, variables) -> None:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            where = (where + "." + node.name).lstrip(".")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            variables = variables | variables_naming_git(node)
        if isinstance(node, ast.Call) and not starts_a_process(called):
            called = callee(node, imported)
        if isinstance(node, (ast.List, ast.Tuple)) and node.elts and is_git_program(node.elts[0]):
            found.append((where, called, " ".join(str(e.value) for e in node.elts if isinstance(e, ast.Constant))))
            return
        if starts_a_process(called):
            if mentions_git(node):
                found.append((where, called, node.value))
            elif isinstance(node, ast.Name) and node.id in variables:
                found.append((where, called, node.id))
        for child in ast.iter_child_nodes(node):
            visit(child, where, called, variables)

    visit(tree, "", "", variables_naming_git(tree))
    return found


def git_calls_in_tree(root: Path):
    found = {}
    for path in sorted(root.rglob("*.py")):
        if path == root / "gitutil.py":
            continue
        calls = direct_git_calls(path.read_text(encoding="utf-8"))
        if calls:
            found[path.relative_to(root).as_posix()] = calls
    return found


class GitCallsTest(unittest.TestCase):
    def test_only_gitutil_and_the_runner_users_own_fetch_start_git(self):
        found = git_calls_in_tree(Path(SOURCE))
        self.assertEqual(found, {"runas.py": [RUNNER_USERS_OWN_FETCH]}, "run git through kit.gitutil, so gitutil.as_user covers the call")

    def test_only_the_top_level_gitutil_is_exempt(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "nested").mkdir()
            for name in ("gitutil.py", "nested/gitutil.py", "nested/helper.py"):
                (root / name).write_text('subprocess.Popen(["git", "log"])', encoding="utf-8")
            self.assertEqual(set(git_calls_in_tree(root)), {"nested/gitutil.py", "nested/helper.py"})

    def test_other_ways_to_build_the_call_are_found(self):
        for source in ('import subprocess\nsubprocess.run(["git", "log"])', 'args = ["git", "log"]\nsubprocess.run(args)',
                       'subprocess.Popen(("git", "log"))', 'subprocess.run(env + ["git"] + args)', 'os.system("git log")',
                       'subprocess.run("git log", shell=True)', 'cmd = "git log"\nsubprocess.run(cmd, shell=True)',
                       'cmd: str = "git log"\nsubprocess.run(cmd, shell=True)',
                       'def a():\n    cmd: str = "git log"\n    os.system(cmd)',
                       'if (cmd := "git log"):\n    os.system(cmd)',
                       'subprocess.run(shlex.split("git log"))', 'cmd = "git log"\nsubprocess.Popen(list(shlex.split(cmd)))',
                       'print(subprocess.run(shlex.split("git log")))',
                       'tool = "git"\nsubprocess.run([tool, "log"])', 'subprocess.run(["sh", "-c", "git log"])',
                       'subprocess.run(["/usr/bin/git", "log"])', 'os.system("/usr/bin/git log")', 'helper(["git", "log"])', 'subprocess.run(["sudo", "git", "log"])',
                       'subprocess.run(f"git log {ref}", shell=True)', 'from subprocess import run\nrun("git log", shell=True)',
                       'from subprocess import run as start\nstart("git log", shell=True)', 'import subprocess as sp\nsp.run("git log", shell=True)',
                       'from os import system\nsystem("git log")', 'os.system("  git log")', 'os.system("git\\tlog")',
                       'os.system("cd x && git log")', 'os.system("LANG=C git log")', 'os.system("(git log)")',
                       'def a():\n    cmd = "git log"\n    subprocess.run(cmd)', 'cmd = "git log"\ndef a():\n    os.popen(cmd)'):
            self.assertTrue(direct_git_calls(source), source)
        for source in ('gitutil.run(["log"])', 'print("git log failed")', 'names = ["gitutil", "git"]', 'cmd = "git log"\nprint(cmd)',
                       'run("git log")', 'os.path.join(root, ".gitignore")', 'cmd: str\nos.system(cmd)',
                       'cmd: str = "echo ok"\nsubprocess.run(cmd, shell=True)',
                       'print(shlex.split("git log"))', 'subprocess.run(shlex.split("echo ok"))',
                       'def a():\n    cmd = "git log"\ndef b(cmd):\n    subprocess.run(cmd)', 'cmd = "git log"\nos.getenv(cmd)'):
            self.assertEqual(direct_git_calls(source), [], source)

    def test_another_git_call_beside_the_runner_users_fetch_is_not_excused(self):
        fetch = "        self._sudo(env + ['git', '-c', 'safe.directory=*'] + args)\n"
        start = "class OtherUser:\n    def prepare(self):\n" + fetch
        self.assertEqual(direct_git_calls(start), [RUNNER_USERS_OWN_FETCH])
        for extra in (fetch, "        self._sudo(['git', 'log'])\n", "        subprocess.run(['git', 'log'])\n"):
            self.assertEqual(len(direct_git_calls(start + extra)), 2, extra)


if __name__ == "__main__":
    unittest.main()
