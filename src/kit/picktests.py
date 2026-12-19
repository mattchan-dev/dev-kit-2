"""Picked tests: on the agent's own machine, `kit check` runs only the tests tied to the edits since the last local pass.

Opt in per check row with `pick=trace`; `pick-all=` lists path prefixes whose change runs every test. Every run of such a
row is traced: each test records the functions it ran (in its own process and in every Python process it starts), the
modules it loaded or that the code it ran imports from, and the repo files it opened, into a map kept in the agent's kit cache, never in git. The next run diffs the working tree
against the tree of the last pass and picks the tests that ran an edited function, touched a file edited outside any
function, opened an edited file, or belong to a `suite` row (`tests=` id prefixes) whose folders changed. Anything
unsure runs every test: no map yet, a changed check row or test tool, a `pick-all=` path or kit-settings, a new or
deleted Python file that is not a test file, a deleted file a test used, or a base tree git no longer has.

The test command gets KIT_PICK_FILE (JSON: `run`, the picked test ids, and `known`, every id in the map; a test it finds
that is not known is new and runs too), KIT_TRACE_DIR, and a hook folder first on PYTHONPATH whose `kit_trace` module
the runner calls around each test: `kit_trace.begin(test_id)` and `kit_trace.end(outcome)` (ok, skip, fail or error).
Tests that failed are kept in the map and run every time until they pass. A process started inside a test writes its
trace when it exits, execs or gets SIGTERM; one that never writes it (SIGKILL, os._exit, still running at the end) leaves
a marker, and its test runs every time until a run traces it fully; so does a test that starts a Python whose
environment drops PYTHONPATH or the KIT_TRACE_ variables. A Python started through `sudo` or with `-I`/`-E`, or a
program that is not Python, is not traced at all: edits to code that only such a process runs are not seen,
and the Runner's full check is what catches them. A test runner started inside a traced test
does not split its own tests out: everything it runs counts for the outer test (a `pick=trace` kit check started there
traces into its own folder instead). A picked pass is never saved as a
whole-check pass. The Runner, the Gatekeeper, CI and the scheduler never pick: their full check runs every test.
"""
import ast
import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import stat
import tempfile
import time
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

from kit import checkcache, errors, gitutil, rules
from kit.settings import Row, Settings

FORMAT = 1
ALWAYS_ALL = ("kit-settings",)

HOOK_TRACE = r'''import atexit
import os
import signal
import sys
import threading
import types

_calls = set()
_opens = set()
_count = [0]
_started = [False]
_outcome = [""]
_before = [set()]
_mark = [""]
_image = os.urandom(4).hex()
_nested = bool(os.environ.get("KIT_TRACE_TEST"))


def _profile(frame, event, arg):
    if event == "call":
        code = frame.f_code
        _calls.add((code.co_filename, code.co_firstlineno))


def _audit(event, args):
    if event == "open" and args and isinstance(args[0], str) and not args[0].endswith((".py", ".pyc")):
        _opens.add(args[0])
    elif event == "subprocess.Popen" and len(args) >= 4:
        _check_child(args[0], args[1], args[3])
    elif event == "os.exec" and len(args) >= 3:
        _check_child(args[0], args[1], args[2])
        _close()


def _is_python(program, argv):
    if program:
        first = program
    elif isinstance(argv, (str, bytes)):
        words = argv.split()
        first = words[0] if words else ""
    else:
        items = list(argv)
        first = items[0] if items else ""
    if isinstance(first, bytes):
        first = first.decode("utf-8", "replace")
    first = os.fspath(first) if first else ""
    return os.path.basename(first).startswith("python") or (bool(first) and os.path.realpath(first) == os.path.realpath(sys.executable))


def _check_child(program, argv, env):
    test = os.environ.get("KIT_TRACE_TEST", "")
    folder = os.environ.get("KIT_TRACE_DIR", "")
    if not test or not folder or env is None:
        return
    keys = {k.decode() if isinstance(k, bytes) else k for k in env}
    if {"KIT_TRACE_DIR", "KIT_TRACE_TEST", "PYTHONPATH"} <= keys:
        return
    try:
        if not _is_python(program, argv):
            return
        path = os.path.join(folder, "%d-%s.blind" % (os.getpid(), os.urandom(4).hex()))
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(test + "\n")
    except Exception:
        pass


def start():
    if _started[0]:
        return
    _started[0] = True
    sys.setprofile(_profile)
    threading.setprofile(_profile)
    sys.addaudithook(_audit)
    atexit.register(_close)
    os.register_at_fork(after_in_child=_forked)
    if _nested:
        _open_mark()
        _catch_term()


def _catch_term():
    try:
        if signal.getsignal(signal.SIGTERM) == signal.SIG_DFL:
            signal.signal(signal.SIGTERM, _terminated)
    except (ValueError, OSError):
        pass


def _open_mark():
    folder = os.environ.get("KIT_TRACE_DIR", "")
    test = os.environ.get("KIT_TRACE_TEST", "")
    if not folder or not test:
        return
    path = os.path.join(folder, "%d.open" % os.getpid())
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(test + "\n")
        _mark[0] = path
    except OSError:
        pass


def _close():
    flush()
    if _mark[0]:
        try:
            os.remove(_mark[0])
        except OSError:
            pass
        _mark[0] = ""


def _terminated(signum, frame):
    _close()
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    os.kill(os.getpid(), signal.SIGTERM)


def _forked():
    global _image
    _image = os.urandom(4).hex()
    _calls.clear()
    _opens.clear()
    _mark[0] = ""
    _open_mark()
    if not _mark[0]:
        return
    _catch_term()
    util = sys.modules.get("multiprocessing.util")
    if util is not None:
        util.register_after_fork(_close, lambda _: util.Finalize(None, _close, exitpriority=100))


def flush():
    test = os.environ.get("KIT_TRACE_TEST", "")
    folder = os.environ.get("KIT_TRACE_DIR", "")
    calls, opens = list(_calls), list(_opens)
    _calls.clear()
    _opens.clear()
    if not test or not folder:
        return
    modules = set()
    loaded = dict(sys.modules)
    by_file = {}
    for key, module in loaded.items():
        name = getattr(module, "__file__", None)
        if isinstance(name, str):
            by_file[name] = module
            if key not in _before[0]:
                modules.add(name)
    for name in {name for name, _ in calls}:
        module = by_file.get(name)
        if module is None:
            continue
        for value in list(vars(module).values()):
            try:
                if isinstance(value, types.ModuleType):
                    found = getattr(value, "__file__", None)
                else:
                    owner = loaded.get(getattr(value, "__module__", None) or "")
                    found = getattr(owner, "__file__", None)
            except Exception:
                found = None
            if isinstance(found, str):
                modules.add(found)
    lines = ["T " + test]
    if _outcome[0]:
        lines.append("R " + _outcome[0])
        _outcome[0] = ""
    lines += ["F %s\t%d" % (name, line) for name, line in calls]
    lines += ["M " + name for name in modules]
    lines += ["O " + name for name in opens if not name.startswith(folder)]
    _count[0] += 1
    path = os.path.join(folder, "%d-%s-%d-%d.trace" % (os.getpid(), _image, threading.get_ident() % 100000, _count[0]))
    try:
        with open(path, "w", encoding="utf-8", errors="replace") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError:
        pass


def begin(test_id):
    if _nested:
        return
    flush()
    _before[0] = set(sys.modules)
    os.environ["KIT_TRACE_TEST"] = test_id


def end(outcome=""):
    if _nested:
        return
    _outcome[0] = outcome
    flush()
    os.environ["KIT_TRACE_TEST"] = ""
'''

HOOK_SITE = r'''import os
import sys

if os.environ.get("KIT_TRACE_DIR"):
    try:
        import kit_trace
        kit_trace.start()
    except Exception:
        pass

_here = os.path.dirname(os.path.abspath(__file__))
_saved = sys.path[:]
_this = sys.modules.pop("sitecustomize", None)
sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != _here]
try:
    import sitecustomize
except ImportError:
    if _this is not None:
        sys.modules["sitecustomize"] = _this
finally:
    sys.path[:] = _saved
'''


def disabled_reason(role: str, all_tests: bool = False, env: Optional[Dict[str, str]] = None) -> str:
    env = dict(os.environ if env is None else env)
    if all_tests:
        return "--all-tests"
    if env.get("KIT_ALL_TESTS", "") not in ("", "0"):
        return "KIT_ALL_TESTS"
    return checkcache.local_only_reason(role, env)


def pickable(row: Row) -> bool:
    return row.opts.get("pick", "") == "trace"


TIGHTENED: List[str] = []


def cache_root() -> str:
    chosen = os.environ.get("KIT_CACHE_DIR")
    return chosen if chosen else os.path.dirname(checkcache.cache_dir())


def picks_dir() -> str:
    """`picks` in KIT_CACHE_DIR when that is set, else beside the check cache in the kit cache folder."""
    folder = os.path.join(cache_root(), "picks")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    require_private(folder, cache_root())
    return folder


def require_private(folder: str, top: str) -> None:
    """Every traced Python loads the hook from `folder`, so no other user may be able to swap it. Each folder from `folder`
    up to `top` must be this user's, and loses group and other write access (a umask of 002 makes them group-writable);
    each folder above must be this user's or root's, with the sticky bit when anyone can write it (like /tmp)."""
    me = os.getuid()
    path = os.path.realpath(folder)
    top = os.path.realpath(top)
    inside = True
    while True:
        info = os.stat(path)
        if inside:
            bad = info.st_uid != me
            if not bad and info.st_mode & 0o022:
                os.chmod(path, stat.S_IMODE(info.st_mode) & ~0o022)
                TIGHTENED.append(path)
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
            return
        path = parent


def hook_dir() -> str:
    folder = os.path.join(picks_dir(), "hook-%d" % FORMAT)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    require_private(folder, cache_root())
    for name, text in (("kit_trace.py", HOOK_TRACE), ("sitecustomize.py", HOOK_SITE)):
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
    parts = {"format": FORMAT, "hook": hashlib.sha256((HOOK_TRACE + HOOK_SITE).encode()).hexdigest(), "opts": sorted(row.opts.items()), "tools": checkcache.tool_signs(row.opts.get("run", ""), env),
             "path": env.get("PATH", ""), "tool_env": sorted((k, v) for k, v in env.items() if k.startswith(checkcache.TOOL_ENV))}
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def load_map(path: str) -> Optional[Dict[str, object]]:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("format") != FORMAT:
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
            elif kind == "F":
                file_name, _, number = rest.rpartition("\t")
                path = resolver.path(file_name)
                if not path:
                    continue
                units.add(path)
                found = resolver.scopes(path) if path.endswith(".py") else None
                func = function_at(found, int(number)) if found and number.isdigit() else None
                if func:
                    units.add("%s::%s" % (path, func))
            elif kind in ("M", "O"):
                path = resolver.path(rest)
                if path:
                    units.add(path)
    for units in tests.values():
        for path in [u for u in units if "::" not in u and u.endswith(".py") and is_test_file(u)]:
            units.update(resolver.imports(path))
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
        self.paths: List[str] = []

    def describe(self) -> str:
        parts = []
        if self.functions:
            parts.append("%d edited function%s" % (len(self.functions), "" if len(self.functions) == 1 else "s"))
        if self.files:
            parts.append("%d file%s edited outside a function" % (len(self.files), "" if len(self.files) == 1 else "s"))
        if not self.paths:
            return "no edits"
        return " and ".join(parts) or "%d changed file%s" % (len(self.paths), "" if len(self.paths) == 1 else "s")


def is_test_file(path: str) -> bool:
    base = os.path.basename(path)
    return base.startswith("test_") or base.endswith("_test.py")


def hunks(diff: str) -> Dict[str, List[Tuple[int, int, int, int]]]:
    """(old start, old count, new start, new count) per hunk and file. File headers are read only between `diff --git` and the first `@@`, so a removed
    line that starts with `-- ` is never taken for one."""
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
    status = gitutil.run(["diff", "--no-renames", "--name-status", "-z", base, head], cwd=root, check=False).stdout.split("\0")
    pairs = [(status[i], status[i + 1]) for i in range(0, len(status) - 1, 2) if status[i]]
    modified = []
    for kind, path in pairs:
        edits.paths.append(path)
        if path in ALWAYS_ALL or rules.in_any(path, pick_all):
            edits.all_reason = edits.all_reason or "%s changed" % path
        elif kind.startswith(("A", "D")) and path.endswith(".py") and not is_test_file(path):
            edits.all_reason = edits.all_reason or "%s is %s" % (path, "new" if kind.startswith("A") else "deleted")
        elif kind.startswith("D") and path in used:
            edits.all_reason = edits.all_reason or "%s, which tests used, is deleted" % path
        elif kind.startswith(("M", "T")) and path in used:
            modified.append(path)
    if edits.all_reason or not modified:
        return edits
    diff = gitutil.run(["diff", "--no-renames", "-U0", base, head, "--"] + modified, cwd=root, check=False).stdout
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
            what += " (with %d test%s that failed before)" % (len(self.failed), "" if len(self.failed) == 1 else "s")
        if self.untraced:
            what += " (with %d test%s whose processes were not all traced)" % (len(self.untraced), "" if len(self.untraced) == 1 else "s")
        if not self.ids:
            return "picked no tests: none is tied to %s since the last pass (new tests still run); the Runner's full check runs all %d" % (what, total)
        return "picked %d of %d tests for %s since the last pass; the Runner's full check runs all %d" % (len(self.ids), total, what, total)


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
    elif not gitutil.run(["cat-file", "-e", "%s^{tree}" % data.get("tree", "")], cwd=root, check=False).returncode == 0:
        pick.reason = "git no longer has the tree of the last pass"
    else:
        used = {u.split("::", 1)[0] for found in tests.values() for u in found}
        edits = edits_between(root, str(data["tree"]), tree, used, row.list_opt("pick-all"))
        pick.edits = edits
        if edits.all_reason:
            pick.reason = edits.all_reason
        else:
            picked = {t for t, found in tests.items() if found & edits.functions or any(u.split("::", 1)[0] in edits.files for u in found)}
            picked |= suite_tests(settings, edits.paths, tests)
            pick.failed = sorted(t for t in data.get("failed") or [] if t in tests)
            pick.untraced = sorted(t for t in data.get("untraced") or [] if t in tests)
            pick.ids = sorted(picked | set(pick.failed) | set(pick.untraced))
    hooks = hook_dir()
    pick.trace_dir = tempfile.mkdtemp(prefix="trace-", dir=picks_dir())
    pick.notes = ["took group and other write access off %s, which holds the trace hook" % path for path in TIGHTENED]
    del TIGHTENED[:]
    base_env = os.environ if env is None else env
    pick.env = {"KIT_TRACE_DIR": pick.trace_dir, "KIT_TRACE_TEST": "",
                "PYTHONPATH": os.pathsep.join([hooks] + [p for p in base_env.get("PYTHONPATH", "").split(os.pathsep) if p])}
    if pick.ids is not None:
        pick_file = os.path.join(pick.trace_dir, "pick.json")
        with open(pick_file, "w", encoding="utf-8") as handle:
            json.dump({"run": pick.ids, "known": pick.known}, handle)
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
    with map_lock(pick.map_file):
        return pick.notes + fold(pick, ok, tree_after, traced, outcomes, lost)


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
        tests = dict(tests_of(data), **traced)
        if traced:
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
