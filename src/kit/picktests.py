"""Picked tests: on the agent's own machine, `kit check` runs only the tests tied to the edits since the last local pass.

Opt in per check row with `pick=trace`; `pick-all=` lists path prefixes whose change runs every test. Every run of such a
row is traced: each test records the functions it ran (in its own process and in every Python process it starts), the
modules it loaded or that the code it ran imports from, the repo files it opened and the repo folders it listed, into a
map in the check cache folder, never in git. The next run diffs the working tree against the tree of the last pass and
picks the tests that ran an edited function, touched a file edited outside any function, opened an edited file, listed a
folder that gained or lost a file, or belong to a `suite` row (`tests=` id prefixes) whose folders changed. A new or
deleted Python file picks the tests that ran it and the tests that touched any file naming its module as a word (an
import, an `importlib` string, a `try: import` fallback); code only reaches a new file through such a file or an edit.
Anything unsure runs every test: no map yet, a changed check row or test tool, a `pick-all=` path or kit-settings, a
new or deleted Python file whose module name is a standard or installed module (it could shadow it) or a special name
(`__init__`, `__main__`, `sitecustomize`, `usercustomize`, `conftest`, `setup`), a deleted file other than Python that a
test used, or a base tree git no longer has.

The test command gets KIT_PICK_FILE (JSON: `run`, the picked test ids, and `known`, every id in the map; a test it finds
that is not known is new and runs too), KIT_TRACE_DIR, and a hook folder first on PYTHONPATH whose `kit_trace` module
the runner calls around each test: `kit_trace.begin(test_id)` and `kit_trace.end(outcome)` (ok, skip, fail or error).
Tests that failed are kept in the map and run every time until they pass. A process started inside a test writes its
trace when it exits, execs or gets SIGTERM; one that never writes it (SIGKILL, os._exit, still running at the end) leaves
a marker, and its test runs every time until a run traces it fully; so does a test that starts a Python whose
environment drops the hook from PYTHONPATH or the KIT_TRACE_ variables, also through sh or env. A Python started
through `sudo` or with `-I`/`-E`, or a program that is not Python, is not traced at all: edits to code that only such a
process runs are not seen, and the Runner's full check is what catches them. A function that ran while a module was
being imported counts as code outside a function, since every test that loaded the module shares its result; a
memoized function (`functools.lru_cache`) counts only for the tests that ran its body. A test runner started inside a
traced test does not split its own tests out: everything it runs counts for the outer test (a `pick=trace` kit check
started there traces into its own folder instead). A picked pass is never saved as a
whole-check pass. The Runner, the Gatekeeper, CI and the scheduler never pick: their full check runs every test.
"""
import ast
import contextlib
import fcntl
import functools
import hashlib
import json
import os
import pkgutil
import shutil
import stat
import sys
import sysconfig
import tempfile
import time
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

from kit import checkcache, errors, gitutil, rules
from kit.settings import Row, Settings

FORMAT = 1
ALWAYS_ALL = ("kit-settings",)
SPECIAL_MODULES = ("__init__", "__main__", "sitecustomize", "usercustomize", "conftest", "setup")
READ = "#read"
IMPORT_TIME = "@import"


@functools.lru_cache(maxsize=None)
def hook_source(name: str) -> str:
    data = pkgutil.get_data("kit", name)
    if data is None:
        raise errors.KitError("the kit cannot read its own %s, which picked tests copy out as the trace hook" % name)
    return data.decode("utf-8")


def disabled_reason(role: str, all_tests: bool = False, env: Optional[Dict[str, str]] = None) -> str:
    env = dict(os.environ if env is None else env)
    if all_tests:
        return "--all-tests"
    if env.get("KIT_ALL_TESTS", "") not in ("", "0"):
        return "KIT_ALL_TESTS"
    return checkcache.local_only_reason(role, env)


def pickable(row: Row) -> bool:
    return row.opts.get("pick", "") == "trace"


def picks_dir(changed: Optional[List[str]] = None) -> str:
    """`picks` inside the check cache folder (KIT_CACHE_DIR, else ~/.cache/kit/checks)."""
    root = checkcache.cache_dir()
    folder = os.path.join(root, "picks")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    found = require_private(folder, root)
    if changed is not None:
        changed.extend(found)
    return folder


def require_private(folder: str, top: str) -> List[str]:
    """Every traced Python loads the hook from `folder`, so no other user may be able to swap it. Each folder from `folder`
    up to `top` must be this user's, and loses group and other write access (a umask of 002 makes them group-writable);
    each folder above must be this user's or root's, with the sticky bit when anyone can write it (like /tmp)."""
    me = os.getuid()
    path = os.path.realpath(folder)
    top = os.path.realpath(top)
    inside = True
    changed: List[str] = []
    while True:
        info = os.stat(path)
        if inside:
            bad = info.st_uid != me
            if not bad and info.st_mode & 0o022:
                os.chmod(path, stat.S_IMODE(info.st_mode) & ~0o022)
                changed.append(path)
        else:
            bad = info.st_uid not in (me, 0) or (info.st_mode & 0o002 and not info.st_mode & stat.S_ISVTX)
        if bad:
            raise errors.KitError("%s could let another user swap the code every traced test loads from %s: it must be yours "
                                  "(or root's above the cache folder, sticky if anyone can write it); fix its owner or mode, or "
                                  "set KIT_CACHE_DIR to a folder only you can write" % (path, folder))
        if path == top:
            inside = False
        parent = os.path.dirname(path)
        if parent == path:
            return changed
        path = parent


def hook_dir(changed: Optional[List[str]] = None) -> str:
    folder = os.path.join(picks_dir(changed), "hook-%d" % FORMAT)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    found = require_private(folder, checkcache.cache_dir())
    if changed is not None:
        changed.extend(found)
    for name, text in (("kit_trace.py", hook_source("trace_hook.py")), ("sitecustomize.py", hook_source("trace_site.py"))):
        path = os.path.join(folder, name)
        try:
            with open(path, encoding="utf-8") as handle:
                if handle.read() == text:
                    continue
        except OSError:
            pass
        handle_fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=folder)
        with os.fdopen(handle_fd, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(tmp, path)
    return folder


def map_path(root: str, row: Row) -> str:
    name = hashlib.sha256(("%s\0%s" % (os.path.realpath(root), row.name)).encode()).hexdigest()[:32]
    return os.path.join(picks_dir(), name + ".json")


def signature(row: Row, env: Optional[Dict[str, str]] = None) -> str:
    env = dict(os.environ if env is None else env)
    hook = hashlib.sha256((hook_source("trace_hook.py") + hook_source("trace_site.py")).encode()).hexdigest()
    parts = {"format": FORMAT, "hook": hook, "opts": sorted(row.opts.items()),
             "tools": checkcache.tool_signs(row.opts.get("run", ""), env), "path": env.get("PATH", ""),
             "tool_env": sorted((k, v) for k, v in env.items() if k.startswith(checkcache.TOOL_ENV))}
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def load_map(path: str) -> Optional[Dict[str, object]]:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        return None
    units, tests = data.get("units"), data.get("tests")
    if not isinstance(units, list) or not isinstance(tests, dict) or not all(
            isinstance(indexes, list) and all(isinstance(i, int) for i in indexes) for indexes in tests.values()):
        return None
    return data


def save_map(path: str, data: Dict[str, object]) -> None:
    folder = os.path.dirname(path)
    handle, tmp = tempfile.mkstemp(prefix=".tmp-", dir=folder)
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        json.dump(data, out, separators=(",", ":"))
    os.replace(tmp, path)


def tests_of(data: Dict[str, object]) -> Dict[str, Set[str]]:
    units = list(data.get("units") or [])
    found = {}
    for test_id, indexes in dict(data.get("tests") or {}).items():
        found[test_id] = {units[i] for i in indexes if 0 <= i < len(units)}
    return found


def pack(tests: Dict[str, Set[str]]) -> Tuple[List[str], Dict[str, List[int]]]:
    units = sorted({u for found in tests.values() for u in found})
    index = {u: i for i, u in enumerate(units)}
    return units, {test_id: sorted(index[u] for u in found) for test_id, found in sorted(tests.items())}


class Scope:
    def __init__(self, start: int, body: int, end: int, name: str):
        self.start = start
        self.body = body
        self.end = end
        self.name = name


def scopes(text: str) -> Optional[List[Scope]]:
    """Every function in a Python file: first line (decorators included), first body line, last line, qualified name."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    found: List[Scope] = []

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = prefix + child.name
                start = min([child.lineno] + [d.lineno for d in child.decorator_list])
                body = child.body[0].lineno if child.body else child.lineno
                if body == child.lineno:
                    body = child.lineno + 1
                found.append(Scope(start, body, getattr(child, "end_lineno", None) or child.lineno, name))
                walk(child, name + ".")
            elif isinstance(child, ast.ClassDef):
                walk(child, prefix + child.name + ".")
            else:
                walk(child, prefix)
    walk(tree, "")
    return found


def owner_of(found: List[Scope], line: int) -> Optional[str]:
    """The innermost function whose body holds `line`; a decorator or signature line belongs to the scope around it."""
    best = None
    for scope in found:
        if scope.body <= line <= scope.end and (best is None or scope.body >= best.body):
            best = scope
    return best.name if best else None


def function_at(found: List[Scope], line: int) -> Optional[str]:
    """The function a traced code object belongs to, from its first line (a decorated function starts at its decorator)."""
    for scope in found:
        if scope.start == line:
            return scope.name
    return owner_of(found, line)


def repo_files(root: str) -> Set[str]:
    listed = gitutil.run(["ls-files", "-co", "--exclude-standard", "-z"], cwd=root, check=False).stdout
    return {p for p in listed.split("\0") if p}


class Resolver:
    """Turns traced file names (absolute, or inside a zipapp such as build/kit.pyz/kit/x.py) into repo paths."""

    def __init__(self, root: str, files: Set[str]):
        self.root = os.path.realpath(root)
        self.files = files
        self.by_tail: Dict[str, List[str]] = {}
        for path in files:
            parts = path.split("/")
            for i in range(len(parts)):
                self.by_tail.setdefault("/".join(parts[i:]), []).append(path)
        self.cache: Dict[str, Optional[str]] = {}
        self.texts: Dict[str, Optional[List[Scope]]] = {}
        self.imported: Dict[str, Set[str]] = {}

    def path(self, name: str) -> Optional[str]:
        if name in self.cache:
            return self.cache[name]
        found = None
        if ".pyz/" in name or ".pyz\\" in name:
            tail = name.replace("\\", "/").split(".pyz/", 1)[1]
            matches = self.by_tail.get(tail, [])
            found = matches[0] if len(matches) == 1 else None
        elif os.path.isabs(name):
            real = os.path.realpath(name)
            if real.startswith(self.root + os.sep):
                rel = os.path.relpath(real, self.root).replace(os.sep, "/")
                found = rel if rel in self.files else None
        self.cache[name] = found
        return found

    def folder(self, name: str) -> Optional[str]:
        """A listed folder inside the repo as `path/` (the repo root as `./`)."""
        if not os.path.isabs(name):
            return None
        real = os.path.realpath(name)
        if real == self.root:
            return "./"
        if real.startswith(self.root + os.sep):
            return os.path.relpath(real, self.root).replace(os.sep, "/") + "/"
        return None

    def module(self, dotted: str) -> Optional[str]:
        tail = dotted.replace(".", "/")
        for candidate in (tail + ".py", tail + "/__init__.py"):
            matches = self.by_tail.get(candidate, [])
            if len(matches) == 1:
                return matches[0]
        return None

    def imports(self, path: str) -> Set[str]:
        """The repo files a Python file imports, whenever they were loaded: a test that reads a constant through
        `from x import C` is tied to x even when an earlier test in the same worker loaded it."""
        if path in self.imported:
            return self.imported[path]
        found: Set[str] = set()
        try:
            with open(os.path.join(self.root, path), encoding="utf-8") as handle:
                tree = ast.parse(handle.read())
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            tree = None
        package = path.rsplit("/", 1)[0].replace("/", ".") if "/" in path else ""
        for node in ast.walk(tree) if tree else []:
            names: List[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    parts = package.split(".") if package else []
                    parts = parts[:len(parts) - node.level + 1] if node.level > 1 else parts
                    base = ".".join(p for p in parts + ([base] if base else []) if p)
                names = [base] + ["%s.%s" % (base, alias.name) if base else alias.name for alias in node.names]
            for name in names:
                target = self.module(name) if name else None
                if target and target != path:
                    found.add(target)
        self.imported[path] = found
        return found

    def scopes(self, path: str) -> Optional[List[Scope]]:
        if path not in self.texts:
            try:
                with open(os.path.join(self.root, path), encoding="utf-8") as handle:
                    self.texts[path] = scopes(handle.read())
            except (OSError, UnicodeDecodeError):
                self.texts[path] = None
        return self.texts[path]


def read_traces(folder: str, resolver: Resolver) -> Tuple[Dict[str, Set[str]], Dict[str, str]]:
    tests: Dict[str, Set[str]] = {}
    outcomes: Dict[str, str] = {}
    try:
        names = os.listdir(folder)
    except OSError:
        return tests, outcomes
    for name in names:
        if not name.endswith(".trace"):
            continue
        try:
            with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as handle:
                lines = handle.read().splitlines()
        except OSError:
            continue
        if not lines or not lines[0].startswith("T "):
            continue
        units = tests.setdefault(lines[0][2:], set())
        for line in lines[1:]:
            kind, _, rest = line.partition(" ")
            if kind == "R":
                outcomes[lines[0][2:]] = rest
            elif kind in ("F", "I"):
                file_name, _, number = rest.rpartition("\t")
                path = resolver.path(file_name)
                if not path:
                    continue
                units.add(path)
                found = resolver.scopes(path) if path.endswith(".py") else None
                func = function_at(found, int(number)) if found and number.isdigit() else None
                if func:
                    units.add("%s::%s%s" % (path, func, IMPORT_TIME if kind == "I" else ""))
            elif kind == "M":
                path = resolver.path(rest)
                if path:
                    units.add(path)
            elif kind == "O":
                path = resolver.path(rest)
                if path:
                    units.add(path + READ if path.endswith(".py") else path)
            elif kind == "L":
                listed = resolver.folder(rest)
                if listed:
                    units.add(listed)
    for units in tests.values():
        for path in [u for u in units if "::" not in u and u.endswith(".py") and is_test_file(u)]:
            units.update(resolver.imports(path))
        units.difference_update([u for u in units if u.endswith(READ) and u[:-len(READ)] in units])
    return tests, outcomes


def untraced(folder: str) -> Set[str]:
    """Tests with a process that started traced but never wrote its trace (killed, os._exit, or still running), or that
    started a Python with an environment that drops the trace variables."""
    found: Set[str] = set()
    try:
        names = os.listdir(folder)
    except OSError:
        return found
    for name in names:
        if name.endswith((".open", ".blind")):
            try:
                with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as handle:
                    test = handle.read().strip()
            except OSError:
                continue
            if test:
                found.add(test)
    return found


class Edits:
    def __init__(self):
        self.all_reason = ""
        self.functions: Set[str] = set()
        self.files: Set[str] = set()
        self.folders: Set[str] = set()
        self.namers: Set[str] = set()
        self.modules: Set[str] = set()
        self.paths: List[str] = []

    def describe(self) -> str:
        parts = []
        if self.functions:
            parts.append("%d edited function%s" % (len(self.functions), "" if len(self.functions) == 1 else "s"))
        if self.files:
            parts.append("%d file%s edited outside a function or in code run at import"
                         % (len(self.files), "" if len(self.files) == 1 else "s"))
        if self.folders:
            parts.append("files added or deleted in %s, which tests list" % ", ".join(sorted(self.folders)))
        if self.modules:
            parts.append("new or deleted module%s %s" % ("" if len(self.modules) == 1 else "s", ", ".join(sorted(self.modules))))
        if not self.paths:
            return "no edits"
        return " and ".join(parts) or "%d changed file%s" % (len(self.paths), "" if len(self.paths) == 1 else "s")


@functools.lru_cache(maxsize=None)
def installed_module(name: str) -> bool:
    """True when `name` is a built-in, standard or installed top-level module, which a new repo file of that name could
    shadow (or a deleted one could have been shadowing). Looks at file names only, never imports."""
    if name in sys.builtin_module_names or name in getattr(sys, "stdlib_module_names", ()):
        return True
    paths = sysconfig.get_paths()
    folders = {paths.get(key) for key in ("stdlib", "platstdlib", "purelib", "platlib")}
    folders |= {os.path.join(folder, "lib-dynload") for folder in list(folders) if folder}
    for folder in folders:
        if not folder or not os.path.isdir(folder):
            continue
        if os.path.exists(os.path.join(folder, name + ".py")) or os.path.isdir(os.path.join(folder, name)):
            return True
        if any(entry.split(".", 1)[0] == name for entry in os.listdir(folder) if entry.endswith((".so", ".pyd"))):
            return True
    return False


def module_namers(root: str, tree: str, name: str, skip: str) -> Set[str]:
    """Python files in `tree` that name module `name` as a whole word, except `skip`."""
    found = gitutil.run(["grep", "-l", "-w", "-F", "-e", name, tree, "--", "*.py"], cwd=root, check=False).stdout
    paths = {line.split(":", 1)[1] for line in found.splitlines() if ":" in line}
    return paths - {skip}


def is_test_file(path: str) -> bool:
    base = os.path.basename(path)
    return base.startswith("test_") or base.endswith("_test.py")


def hunks(diff: str) -> Dict[str, List[Tuple[int, int, int, int]]]:
    """(old start, old count, new start, new count) per hunk and file. File headers are read only between `diff --git`
    and the first `@@`, so a removed line that starts with `-- ` is never taken for one."""
    found: Dict[str, List[Tuple[int, int, int, int]]] = {}
    path = None
    header = False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            header, path = True, None
        elif header and line.startswith("--- "):
            path = line[6:] if line.startswith("--- a/") else None
        elif line.startswith("@@ "):
            header = False
            if not path:
                continue
            old_start, _, old_count = line.split(" ")[1][1:].partition(",")
            new_start, _, new_count = line.split(" ")[2][1:].partition(",")
            found.setdefault(path, []).append((int(old_start), int(old_count) if old_count else 1,
                                               int(new_start), int(new_count) if new_count else 1))
    return found


def range_owners(found: List[Scope], start: int, count: int) -> Set[Optional[str]]:
    """The functions a hunk side's lines belong to; None when a line is outside every function body. An empty side
    (a pure insertion or deletion) belongs to a function only when the lines on both sides of the gap do."""
    if count:
        return {owner_of(found, n) for n in range(start, start + count)}
    inside = owner_of(found, start)
    return {inside if inside and owner_of(found, start + 1) == inside else None}


def edits_between(root: str, base: str, head: str, used: Set[str], pick_all: List[str]) -> Edits:
    edits = Edits()
    listed = gitutil.run(["diff", "--no-renames", "--name-status", "-z", base, head], cwd=root, check=False)
    if listed.returncode != 0:
        edits.all_reason = "git could not diff the last pass against this tree"
        return edits
    status = listed.stdout.split("\0")
    pairs = [(status[i], status[i + 1]) for i in range(0, len(status) - 1, 2) if status[i]]
    modified = []
    for kind, path in pairs:
        edits.paths.append(path)
        if kind.startswith(("A", "D")):
            parent = path.rsplit("/", 1)[0] + "/" if "/" in path else "./"
            if parent in used:
                edits.folders.add(parent)
        if path in ALWAYS_ALL or rules.in_any(path, pick_all):
            edits.all_reason = edits.all_reason or "%s changed" % path
        elif kind.startswith(("A", "D")) and path.endswith(".py") and not is_test_file(path):
            name = os.path.basename(path)[:-3]
            state = "new" if kind.startswith("A") else "deleted"
            if name in SPECIAL_MODULES or not name.isidentifier():
                edits.all_reason = edits.all_reason or "%s is %s" % (path, state)
            elif installed_module(name):
                edits.all_reason = edits.all_reason or "%s is %s and could shadow the module %s" % (path, state, name)
            else:
                edits.modules.add(name)
                if path in used:
                    edits.namers.add(path)
                edits.namers |= module_namers(root, head, name, path) | module_namers(root, base, name, path)
        elif kind.startswith("D") and path in used and not is_test_file(path):
            edits.all_reason = edits.all_reason or "%s, which tests used, is deleted" % path
        elif kind.startswith(("M", "T")) and path in used:
            modified.append(path)
    if edits.all_reason or not modified:
        return edits
    changed = gitutil.run(["diff", "--no-renames", "--src-prefix=a/", "--dst-prefix=b/", "-U0", base, head, "--"] + modified,
                          cwd=root, check=False)
    if changed.returncode != 0:
        edits.all_reason = "git could not diff the edited files"
        return edits
    diff = changed.stdout
    ranges = hunks(diff)
    for path in modified:
        found = scopes(gitutil.show(base, path, cwd=root) or "") if path.endswith(".py") else None
        found_now = scopes(gitutil.show(head, path, cwd=root) or "") if path.endswith(".py") else None
        if found is None or found_now is None:
            edits.files.add(path)
            continue
        for old_start, old_count, new_start, new_count in ranges.get(path, [(0, 0, 0, 0)]):
            owners = range_owners(found, old_start, old_count)
            if new_count:
                owners |= range_owners(found_now, new_start, new_count)
            if None in owners:
                edits.files.add(path)
                break
            edits.functions.update("%s::%s" % (path, name) for name in owners)
    return edits


def plural(count: int, word: str) -> str:
    return "%d %s%s" % (count, word, "" if count == 1 else "s")


class Pick:
    def __init__(self, root: str, row: Row, map_file: str, data: Optional[Dict[str, object]], sig: str, tree: str):
        self.root = root
        self.row = row
        self.map_file = map_file
        self.data = data
        self.signature = sig
        self.tree = tree
        self.ids: Optional[List[str]] = None
        self.known: List[str] = []
        self.reason = ""
        self.edits: Optional[Edits] = None
        self.failed: List[str] = []
        self.untraced: List[str] = []
        self.notes: List[str] = []
        self.trace_dir = ""
        self.env: Dict[str, str] = {}

    def line(self) -> str:
        total = len(self.known)
        if self.ids is None:
            return "all tests: %s; the picking map is rebuilt from this run" % self.reason
        what = self.edits.describe() if self.edits else "the edits"
        if self.failed:
            what += " (with %s that failed before)" % plural(len(self.failed), "test")
        if self.untraced:
            what += " (with %s whose processes were not all traced)" % plural(len(self.untraced), "test")
        everything = "the Runner's full check runs all %d" % total
        if not self.ids:
            return "picked no tests: none is tied to %s since the last pass (new tests still run); %s" % (what, everything)
        return "picked %d of %d tests for %s since the last pass; %s" % (len(self.ids), total, what, everything)


def suite_tests(settings: Settings, changed: Iterable[str], known: Iterable[str]) -> Set[str]:
    picked: Set[str] = set()
    changed = list(changed)
    for suite in settings.of("suite"):
        prefixes = suite.list_opt("tests")
        if prefixes and any(rules.in_any(p, suite.list_opt("folders")) for p in changed):
            picked.update(t for t in known if any(t == p or t.startswith(p + ".") for p in prefixes))
    return picked


def prepare(root: str, row: Row, settings: Settings, tree: str, env: Optional[Dict[str, str]] = None) -> Pick:
    map_file = map_path(root, row)
    sig = signature(row, env)
    data = load_map(map_file)
    pick = Pick(root, row, map_file, data, sig, tree)
    tests = tests_of(data) if data else {}
    pick.known = sorted(tests)
    if not data:
        pick.reason = "no picking map yet"
    elif data.get("signature") != sig:
        pick.reason = "the check row or its test tools changed"
    elif not tests:
        pick.reason = "the map holds no tests"
    elif gitutil.run(["cat-file", "-e", "%s^{tree}" % data.get("tree", "")], cwd=root, check=False).returncode != 0:
        pick.reason = "git no longer has the tree of the last pass"
    else:
        used = {u.split("::", 1)[0].split(READ, 1)[0] for found in tests.values() for u in found}
        edits = edits_between(root, str(data["tree"]), tree, used, row.list_opt("pick-all"))
        pick.edits = edits
        if edits.all_reason:
            pick.reason = edits.all_reason
        else:
            import_time = {u[:-len(IMPORT_TIME)] for found in tests.values() for u in found if u.endswith(IMPORT_TIME)}
            edits.files |= {name.split("::", 1)[0] for name in edits.functions & import_time}
            read = {path + READ for path in edits.paths}
            picked = {t for t, found in tests.items()
                      if found & (edits.functions | edits.folders | read)
                      or any(u.split("::", 1)[0] in edits.files or u.split("::", 1)[0] in edits.namers for u in found)}
            picked |= suite_tests(settings, edits.paths, tests)
            pick.failed = sorted(t for t in data.get("failed") or [] if t in tests)
            pick.untraced = sorted(t for t in data.get("untraced") or [] if t in tests)
            pick.ids = sorted(picked | set(pick.failed) | set(pick.untraced))
    changed: List[str] = []
    hooks = hook_dir(changed)
    pick.trace_dir = tempfile.mkdtemp(prefix="trace-", dir=picks_dir())
    pick.notes = ["took group and other write access off %s, which holds the trace hook" % path for path in changed]
    base_env = os.environ if env is None else env
    pick.env = {"KIT_TRACE_DIR": pick.trace_dir, "KIT_TRACE_TEST": "",
                "PYTHONPATH": os.pathsep.join([hooks] + [p for p in base_env.get("PYTHONPATH", "").split(os.pathsep) if p])}
    if pick.ids is not None:
        pick_file = os.path.join(pick.trace_dir, "pick.json")
        try:
            with open(pick_file, "w", encoding="utf-8") as handle:
                json.dump({"run": pick.ids, "known": pick.known}, handle)
        except OSError:
            discard(pick)
            raise
        pick.env["KIT_PICK_FILE"] = pick_file
    return pick


def discard(pick: Pick) -> None:
    shutil.rmtree(pick.trace_dir, ignore_errors=True)


@contextlib.contextmanager
def map_lock(map_file: str) -> Iterator[None]:
    with open(map_file + ".lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def finish(pick: Pick, ok: bool, tree_after: str) -> List[str]:
    """Fold this run's traces into the map. Only a pass on an unchanged tree moves the map's base to this tree. Two checks
    at once take turns, and each folds into the map as the other left it, so neither loses the other's failed tests."""
    try:
        traced, outcomes = read_traces(pick.trace_dir, Resolver(pick.root, repo_files(pick.root)))
        lost = untraced(pick.trace_dir)
    finally:
        discard(pick)
    try:
        with map_lock(pick.map_file):
            return pick.notes + fold(pick, ok, tree_after, traced, outcomes, lost)
    except OSError as problem:
        return pick.notes + ["picking map not saved: %s" % problem]


def fold(pick: Pick, ok: bool, tree_after: str, traced: Dict[str, Set[str]], outcomes: Dict[str, str], lost: Set[str]) -> List[str]:
    notes: List[str] = []
    failed = {t for t, outcome in outcomes.items() if outcome in ("fail", "error")}
    known_outcome = ok or bool(failed)
    for test in lost:
        traced.setdefault(test, set())
    unchanged = tree_after == pick.tree
    current = load_map(pick.map_file)
    data = current if current and current.get("signature") == pick.signature else (pick.data or {})
    if pick.ids is None:
        if not traced:
            try:
                os.remove(pick.map_file)
            except OSError:
                pass
            return ["no picking map: the test command recorded no traces (its runner must call kit_trace.begin and end)"]
        if not unchanged or not known_outcome:
            return ["picking map not saved: %s" % ("the working tree changed while the tests ran" if not unchanged
                                                   else "the tests failed and the runner did not say which")]
        tests, base, still, blind = traced, pick.tree, failed, lost
    else:
        tests = {**tests_of(data), **traced} if unchanged else tests_of(data)
        if traced and unchanged:
            for gone in set(pick.ids) - set(traced):
                tests.pop(gone, None)
        moved = unchanged and known_outcome
        base = pick.tree if moved else str(data.get("tree", ""))
        still = (set(data.get("failed") or []) - set(traced)) | failed if moved else set(data.get("failed") or []) | failed
        blind = (set(data.get("untraced") or []) - set(traced)) | lost if moved else set(data.get("untraced") or []) | lost
        if not unchanged:
            notes.append("the working tree changed while the tests ran; the next run picks from the last pass")
    if failed:
        notes.append("%d failing test%s will run again on every check until %s" % (len(failed), "" if len(failed) == 1 else "s",
                                                                                 "it passes" if len(failed) == 1 else "they pass"))
    if lost:
        notes.append("%d test%s started a process that never wrote its trace (killed, os._exit, still running, or a Python started "
                     "with an environment that drops PYTHONPATH or the KIT_TRACE_ variables); %s on every check "
                     "until a run traces %s fully" % (len(lost), "" if len(lost) == 1 else "s", "it runs" if len(lost) == 1 else "they run",
                                                      "it" if len(lost) == 1 else "them"))
    units, packed = pack(tests)
    save_map(pick.map_file, {"format": FORMAT, "signature": pick.signature, "tree": base, "saved": time.strftime("%Y-%m-%d %H:%M:%S"),
                             "units": units, "tests": packed, "failed": sorted(t for t in still if t in tests),
                             "untraced": sorted(t for t in blind if t in tests)})
    return notes
