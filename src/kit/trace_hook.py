"""The picked-tests trace hook, copied out as `kit_trace` to a folder first on PYTHONPATH; see kit.picktests."""
import atexit
import os
import signal
import sys
import threading
import types

_calls = set()
_import_calls = set()
_importing_modules = []
_opens = set()
_lists = set()
_here = os.path.dirname(os.path.abspath(__file__))
_wrappers = ("sh", "bash", "zsh", "dash", "env")
_argv_limit = 64
_count = [0]
_started = [False]
_outcome = [""]
_before = [set()]
_mark = [""]
_image = os.urandom(4).hex()
_nested = bool(os.environ.get("KIT_TRACE_TEST"))
_folder = os.environ.get("KIT_TRACE_DIR", "")
_test = [os.environ.get("KIT_TRACE_TEST", "")]


def _profile(frame, event, arg):
    if event == "call":
        code = frame.f_code
        _calls.add((code.co_filename, code.co_firstlineno))
        if _importing_modules:
            _import_calls.add((code.co_filename, code.co_firstlineno))
        if code.co_name == "<module>" and frame.f_back is not None and frame.f_back.f_code.co_filename.startswith("<frozen importlib"):
            _importing_modules.append(frame)
    elif event == "return" and _importing_modules and _importing_modules[-1] is frame:
        _importing_modules.pop()


def _path_like(value):
    return isinstance(value, (str, bytes)) or hasattr(value, "__fspath__")


def _absolute(path):
    try:
        return os.path.abspath(path)
    except OSError:
        return None


_bookkeeping = ("<frozen importlib._bootstrap>",) + tuple(
    os.path.join(os.path.dirname(os.__file__), name) for name in ("traceback.py", "linecache.py", "runpy.py"))


def _bookkeeping_call():
    try:
        frame = sys._getframe(2)
    except ValueError:
        return True
    while frame is not None:
        if frame.f_code.co_filename in _bookkeeping:
            return True
        frame = frame.f_back
    return False


def _audit(event, args):
    if event == "open" and args and _path_like(args[0]) and not (_text(args[0]).endswith((".py", ".pyc")) and _bookkeeping_call()):
        found = _absolute(_text(args[0]))
        if found:
            _opens.add(found)
    elif event in ("os.listdir", "os.scandir") and args and not _bookkeeping_call():
        target = "." if args[0] is None else args[0]
        found = _absolute(_text(target)) if _path_like(target) else None
        if found:
            _lists.add(found)
    elif event == "subprocess.Popen" and len(args) >= 4:
        _argv_files(args[0], args[1], args[2])
        _check_child(args[0], args[1], args[3])
    elif event == "os.exec" and len(args) >= 3:
        _argv_files(args[0], args[1], None)
        _check_child(args[0], args[1], args[2])
        _close()


def _text(value):
    value = os.fspath(value)
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value


def _shell_words(text):
    """The words a shell would see: quotes and backslashes are taken off, and an operator such as `;` ends a word."""
    words, word, quote, started, escaped = [], "", "", False, False
    for char in text:
        if escaped:
            word, escaped = word + char, False
        elif char == "\\" and quote != "'":
            started = escaped = True
        elif quote:
            if char == quote:
                quote = ""
            else:
                word += char
        elif char in "'\"":
            quote, started = char, True
        elif char.isspace() or char in ";&|()<>":
            if started:
                words.append(word)
            word, started = "", False
        else:
            word, started = word + char, True
    return words + [word] if started else words


def _argv_files(program, argv, cwd):
    try:
        words = [_text(argv)] if isinstance(argv, (str, bytes)) else [_text(w) for w in argv if _path_like(w)]
        if program is not None and _path_like(program):
            words.append(_text(program))
        base = _text(cwd) if cwd is not None and _path_like(cwd) else ""
        tokens = []
        for word in words:
            for token in [word] + _shell_words(word) + word.split():
                if token not in tokens:
                    tokens.append(token)
        for token in tokens[:_argv_limit]:
            path = os.path.join(base, token) if base else token
            if os.path.isfile(path):
                found = _absolute(path)
                if found:
                    _opens.add(found)
    except Exception:
        pass


def _python_word(word):
    return any(first and (os.path.basename(first).startswith("python") or os.path.realpath(first) == os.path.realpath(sys.executable))
               for first in [word] + _shell_words(word)[:1])


def _is_python(program, argv):
    words = _shell_words(_text(argv)) if isinstance(argv, (str, bytes)) else [_text(w) for w in argv]
    if program:
        words = [_text(program)] + words[1:]
    if not words:
        return False
    return _python_word(words[0]) or (os.path.basename(words[0]) in _wrappers and any(_python_word(w) for w in words[1:]))


def _check_child(program, argv, env):
    test = _test[0]
    folder = _folder
    if not test or not folder:
        return
    if env is None:
        env = os.environ
    try:
        values = {_text(k): _text(v) for k, v in env.items()}
        entries = {os.path.realpath(p) for p in values.get("PYTHONPATH", "").split(os.pathsep) if p}
        if values.get("KIT_TRACE_DIR") and "KIT_TRACE_TEST" in values and os.path.realpath(_here) in entries:
            return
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
    folder = _folder
    test = _test[0]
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
    _import_calls.clear()
    del _importing_modules[:]
    _opens.clear()
    _lists.clear()
    _mark[0] = ""
    _open_mark()
    if not _mark[0]:
        return
    _catch_term()
    util = sys.modules.get("multiprocessing.util")
    if util is not None:
        util.register_after_fork(_close, lambda _: util.Finalize(None, _close, exitpriority=100))


def flush():
    test = _test[0]
    folder = _folder
    calls, opens, lists, import_calls = list(_calls), list(_opens), list(_lists), list(_import_calls)
    _calls.clear()
    _import_calls.clear()
    _opens.clear()
    _lists.clear()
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
    lines += ["I %s\t%d" % (name, line) for name, line in import_calls]
    lines += ["M " + name for name in modules]
    lines += ["O " + name for name in opens if not name.startswith(folder)]
    lines += ["L " + name for name in lists if not name.startswith(folder)]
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
    _test[0] = test_id


def end(outcome=""):
    if _nested:
        return
    _outcome[0] = outcome
    flush()
    os.environ["KIT_TRACE_TEST"] = ""
    _test[0] = ""
