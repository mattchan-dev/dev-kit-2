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


GIT_WORD = re.compile(r"""(?:^|[;&|(`\n])\s*(?:(?:\w+=\S+|env|exec|command|sudo(?:\s+-\S+(?:\s+\w+)?)*?)\s+)*"""
                      r"""['"]?(?:[^\s;&|()]+/)?git(?:$|[\s;&|)`'"])""")


def mentions_git(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and bool(GIT_WORD.search(node.value))


def command_words(node: ast.AST):
    """Look at the executable, including the command passed to a shell or launcher, and ignore data arguments."""
    if isinstance(node, (ast.List, ast.Tuple)) and node.elts:
        first, *args = node.elts
        executable = list(command_words(first))
        literal = next((word.value for word in reversed(executable) if isinstance(word, ast.Constant)), "")
        program = str(literal).rsplit("/", 1)[-1]
        if program in ("sh", "bash", "zsh", "dash"):
            for index, arg in enumerate(args[:-1]):
                if isinstance(arg, ast.Constant) and re.fullmatch("-[a-zA-Z]*c[a-zA-Z]*", str(arg.value)):
                    yield from command_words(args[index + 1])
                    return
        if program in ("sudo", "env", "exec", "command"):
            while args and isinstance(args[0], ast.Constant):
                word = str(args[0].value)
                if word.startswith("-"):
                    args = args[2:] if word in ("-u", "-g", "-C", "-h") else args[1:]
                elif "=" in word:
                    args = args[1:]
                else:
                    break
            if args:
                yield from command_words(ast.List(elts=args, ctx=ast.Load()))
            return
        yield from executable
    elif isinstance(node, (ast.Constant, ast.Name)):
        yield node
    else:
        for child in ast.iter_child_nodes(node):
            yield from command_words(child)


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


def variables_naming_git(scope: ast.AST, inherited=()):
    """Follow simple command assignments within a scope. Cycles stop once each name has been visited."""
    found, users = set(inherited), {}
    if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
        found.difference_update(arg.arg for arg in ast.walk(scope.args) if isinstance(arg, ast.arg))
    waiting = list(ast.iter_child_nodes(scope))
    while waiting:
        node = waiting.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = {target.id for target in targets if isinstance(target, ast.Name)}
            for word in command_words(node.value):
                if mentions_git(word):
                    found.update(names)
                elif isinstance(word, ast.Name):
                    users.setdefault(word.id, set()).update(names)
        waiting.extend(ast.iter_child_nodes(node))
    pending = list(found)
    while pending:
        indirect = users.get(pending.pop(), set()) - found
        found.update(indirect)
        pending.extend(indirect)
    return found


def process_commands(node: ast.Call, called: str):
    """Normalize OS launchers to [executable, *argv[1:]]. argv[0] can be an arbitrary display name."""
    named = {keyword.arg: keyword.value for keyword in node.keywords}
    if called.startswith(("os.exec", "os.spawn", "os.posix_spawn")):
        args = node.args[1:] if called.startswith("os.spawn") else node.args
        program = args[0] if args else named.get("path", named.get("file"))
        if called.startswith(("os.execl", "os.spawnl")):
            argv = args[1:-1] if called.endswith("e") else args[1:]
        else:
            vector = args[1] if len(args) > 1 else named.get("argv", named.get("args"))
            if isinstance(vector, (ast.List, ast.Tuple)):
                argv = vector.elts
            else:
                if vector is not None:
                    yield vector
                argv = []
        if program is not None:
            yield ast.List(elts=[program] + argv[1:], ctx=ast.Load())
        return
    command = node.args[0] if node.args else named.get("args", named.get("command", named.get("cmd")))
    if "executable" in named:
        if isinstance(command, (ast.List, ast.Tuple)):
            yield ast.List(elts=[named["executable"]] + command.elts[1:], ctx=ast.Load())
            return
        yield named["executable"]
    if command is not None:
        yield command


def direct_git_calls(source: str):
    """(where, what is called, the words known) for each git call: where is Class.function, and what is called is empty for
    a list outside a call."""
    tree = ast.parse(source)
    for literal in ast.walk(tree):
        if isinstance(literal, ast.Constant) and isinstance(literal.value, bytes):
            literal.value = os.fsdecode(literal.value)
    imported, found = imported_names(tree), []

    def visit(node: ast.AST, where: str, called: str, variables) -> None:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            where = (where + "." + node.name).lstrip(".")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            variables = variables_naming_git(node, variables)
        if isinstance(node, ast.Call):
            called = callee(node, imported)
            if starts_a_process(called):
                for command in process_commands(node, called):
                    for word in command_words(command):
                        if mentions_git(word):
                            found.append((where, called, word.value))
                        elif isinstance(word, ast.Name) and word.id in variables:
                            found.append((where, called, word.id))
        if isinstance(node, (ast.List, ast.Tuple)) and node.elts and is_git_program(node.elts[0]) and not starts_a_process(called):
            found.append((where, called, " ".join(str(e.value) for e in node.elts if isinstance(e, ast.Constant))))
            return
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

    def test_only_commands_and_not_data_arguments_count(self):
        for source in ('subprocess.run(["echo", "git"])', 'subprocess.run(["printf", "git log"])',
                       'message = "git"\nsubprocess.run(["echo", message])', 'subprocess.run(["echo"], cwd="git")',
                       'cmd = ["echo", "git"]\nsubprocess.Popen(cmd)', 'os.system("echo git")',
                       'subprocess.run(["git", "log"], executable="echo")',
                       'subprocess.run(["sh", "-c", "echo git"])', 'subprocess.run(["sudo", "echo", "git"])'):
            self.assertEqual(direct_git_calls(source), [], source)
        for source in ('subprocess.run(args=["git", "status"])', 'subprocess.run(["echo"], executable="git")',
                       'subprocess.run(["sudo", "-u", "runner", "git", "log"])', 'subprocess.run(["env", "X=1", "git"])',
                       'os.system("sudo -u runner git status")', 'subprocess.run(["echo", subprocess.check_output(["git", "status"])])',
                       'subprocess.Popen(["alias", "-c", "git log"], executable="/bin/sh")',
                       'os.spawnvp(0, "git", args)', 'subprocess.run(["sh", "-c", "echo ok && git status"])'):
            self.assertTrue(direct_git_calls(source), source)

    def test_os_launchers_check_the_program_and_shell_command_but_not_the_display_name(self):
        for family in ("exec", "spawn", "posix_spawn"):
            variants = ("", "p") if family == "posix_spawn" else ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")
            for variant in variants:
                launcher = family + variant
                mode = "0, " if family == "spawn" else ""
                env = ", {}" if family == "posix_spawn" or variant.endswith("e") else ""
                for program, arguments, expected in (("/bin/sh", ["alias", "-c", "git status"], True),
                                                     ("bash", ["alias", "-ce", "cd x && git log"], True),
                                                     ("git", ["alias", "log"], True),
                                                     ("echo", ["git", "git status"], False),
                                                     ("sh", ["alias", "-c", "echo git"], False)):
                    argv = ", ".join(map(repr, arguments)) if variant.startswith("l") else repr(arguments)
                    source = "os.%s(%s%r, %s%s)" % (launcher, mode, program, argv, env)
                    self.assertEqual(bool(direct_git_calls(source)), expected, source)

    def test_executable_expressions_are_checked_without_treating_path_arguments_as_programs(self):
        for expression in ('Path("/usr/bin/git")', 'pathlib.Path("/usr/bin") / "git"', 'os.path.join(directory, "git")',
                           'PurePosixPath("git")', 'os.fspath(Path("git"))', 'str(Path("/usr/bin/git"))'):
            self.assertTrue(direct_git_calls('subprocess.run([%s, "status"])' % expression), expression)
            self.assertEqual(direct_git_calls('subprocess.run(["echo", %s])' % expression), [], expression)
        self.assertTrue(direct_git_calls('tool = Path("/usr/bin/git")\nsubprocess.run([tool, "status"])'))
        self.assertTrue(direct_git_calls('subprocess.run([Path("/bin/sh"), "-c", "git status"])'))
        self.assertTrue(direct_git_calls('subprocess.run([Path("/usr/bin") / "env", "git", "status"])'))

    def test_assignment_chains_follow_programs_and_shell_commands_without_following_data(self):
        for source in ('program = "git"\nargs = [program, "status"]\nsubprocess.run(args)',
                       'tool = b"git"\nprogram = tool\nargs = [program]\ncommand = args\nsubprocess.run(command)',
                       'tool = Path("git")\ndef run():\n    args = [tool, "log"]\n    subprocess.call(args)',
                       'line = "git status"\ncmd = ["sh", "-c", line]\nos.execv("/bin/sh", cmd)'):
            self.assertTrue(direct_git_calls(source), source)
        for source in ('word = "git"\nargs = ["echo", word]\nsubprocess.run(args)',
                       'word = "git"\ndef run(word):\n    args = [word]\n    subprocess.run(args)',
                       'one = two\ntwo = one\nsubprocess.run(two)'):
            self.assertEqual(direct_git_calls(source), [], source)

    def test_byte_arguments_follow_the_same_command_rules_as_text(self):
        for source in ('subprocess.run([b"git", b"status"])', 'os.system(b"cd src && git log")',
                       'subprocess.run(b"git status", shell=True)', 'tool = b"/usr/bin/git"\nsubprocess.run([tool])',
                       'os.execv(b"/bin/sh", [b"sh", b"-c", b"git log"])',
                       'subprocess.run([b"sudo", b"-u", b"runner", b"git", b"log"])'):
            self.assertTrue(direct_git_calls(source), source)
        for source in ('subprocess.run([b"echo", b"git"])', 'os.system(b"echo git")'):
            self.assertEqual(direct_git_calls(source), [], source)

    def test_another_git_call_beside_the_runner_users_fetch_is_not_excused(self):
        fetch = "        self._sudo(env + ['git', '-c', 'safe.directory=*'] + args)\n"
        start = "class OtherUser:\n    def prepare(self):\n" + fetch
        self.assertEqual(direct_git_calls(start), [RUNNER_USERS_OWN_FETCH])
        for extra in (fetch, "        self._sudo(['git', 'log'])\n", "        subprocess.run(['git', 'log'])\n"):
            self.assertEqual(len(direct_git_calls(start + extra)), 2, extra)


if __name__ == "__main__":
    unittest.main()
