"""Content-hash cache for project checks run by `kit check` on an agent's machine.

A check that passed on exactly the same inputs is not run again. The key covers the working tree (committed, edited
and untracked files with their modes, minus git-ignored files), the check row, the kit's own code, the Python runtime,
the user, PATH, the KIT_* variables that change behaviour, the variables that steer language tools (TOOL_ENV), and
/bin/sh plus every tool the command names. Git-ignored files (a virtualenv, node_modules, build output) and packages
installed outside the repo are not part of the key: a check that depends on them sets cache=no. Only passes are saved, never a check that changed the tree. The Runner, the Gatekeeper, CI and the scheduler never use the cache.
"""
import functools
import hashlib
import json
import os
import platform
import shlex
import shutil
import sys
import tempfile
import time
from typing import Dict, List, Optional

from kit import VERSION, errors, gitutil, host as hostmod, osusers
from kit.settings import Row

FORMAT = 1
IGNORED_ENV = ("KIT_QUEUE_RANK", "KIT_QUEUE_DIR", "KIT_QUEUE_LOG_DIR", "KIT_NO_CACHE", "KIT_CACHE_DIR")
CI_ENV = ("CI", "GITHUB_ACTIONS")
TOOL_ENV = ("PYTHON", "VIRTUAL_ENV", "CONDA", "NODE", "NPM", "YARN", "GO", "CARGO", "RUST", "JAVA", "GRADLE", "MAVEN",
            "LD_", "DYLD_", "LANG", "LC_")


def disabled_reason(role: str, no_cache: bool = False, env: Optional[Dict[str, str]] = None) -> str:
    env = os.environ if env is None else env
    if no_cache:
        return "--no-cache"
    if env.get("KIT_NO_CACHE", "") not in ("", "0"):
        return "KIT_NO_CACHE"
    return local_only_reason(role, env)


def local_only_reason(role: str, env: Optional[Dict[str, str]] = None) -> str:
    """Why this run is not an agent's own local run (the Runner's roles, CI, the host's service users), or ""."""
    env = os.environ if env is None else env
    if role != "agent":
        return "the %s never uses the cache" % role
    if any(env.get(name, "") not in ("", "false", "0") for name in CI_ENV):
        return "CI never uses the cache"
    if _service_user():
        return "the Runner host's users never use the cache"
    return ""


def _service_user() -> str:
    name = osusers.name_of(os.getuid())
    try:
        configured = set(hostmod.load().users().values())
    except errors.KitError:
        configured = set()
    return name if name in configured | set(hostmod.DEFAULT_USERS.values()) else ""


def cache_dir() -> str:
    folder = os.environ.get("KIT_CACHE_DIR") or os.path.join(
        os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"), "kit", "checks")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    return folder


@functools.lru_cache(maxsize=None)
def kit_code_hash() -> str:
    from kit import runner
    digest = hashlib.sha256()
    pyz = runner.running_pyz()
    if pyz:
        with open(pyz, "rb") as handle:
            digest.update(handle.read())
        return digest.hexdigest()
    package = os.path.dirname(os.path.abspath(__file__))
    for name in sorted(os.listdir(package)):
        if name.endswith(".py"):
            digest.update(name.encode() + b"\0")
            with open(os.path.join(package, name), "rb") as handle:
                digest.update(handle.read())
    return digest.hexdigest()


def _file_sign(path: Optional[str]) -> str:
    if not path:
        return "missing"
    try:
        real = os.path.realpath(path)
        info = os.stat(real)
    except OSError:
        return "missing"
    return "%s:%d:%d:%d:%o" % (real, info.st_size, int(info.st_mtime_ns), info.st_ino, info.st_mode)


def tool_signs(command: str, env: Dict[str, str]) -> Dict[str, str]:
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    names = {"/bin/sh"}
    for word in words:
        if "=" in word or word.startswith("-"):
            continue
        if os.path.isabs(word):
            if os.path.isfile(word) and os.access(word, os.X_OK):
                names.add(word)
        elif "/" not in word and shutil.which(word, path=env.get("PATH", "")):
            names.add(word)
    signs = {}
    for name in sorted(names):
        path = name if os.path.isabs(name) else shutil.which(name, path=env.get("PATH", ""))
        signs[name] = _file_sign(path)
    return signs


def key(tree: str, row: Row, env: Optional[Dict[str, str]] = None) -> str:
    env = dict(os.environ if env is None else env)
    parts = {
        "format": FORMAT,
        "tree": tree,
        "check": row.name,
        "opts": sorted(row.opts.items()),
        "kit": [VERSION, kit_code_hash()],
        "python": [sys.version, sys.executable, platform.platform()],
        "uid": os.getuid(),
        "path": env.get("PATH", ""),
        "env": sorted((k, v) for k, v in env.items() if k.startswith("KIT_") and k not in IGNORED_ENV),
        "tool_env": sorted((k, v) for k, v in env.items() if k.startswith(TOOL_ENV)),
        "tools": tool_signs(row.opts.get("run", ""), env),
    }
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def cacheable(row: Row) -> bool:
    return row.opts.get("cache", "yes") != "no"


def load(entry_key: str) -> Optional[Dict[str, object]]:
    path = os.path.join(cache_dir(), entry_key + ".json")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("key") != entry_key or data.get("ok") is not True:
        return None
    return data


def save(entry_key: str, name: str, lines: List[str], seconds: float) -> None:
    folder = cache_dir()
    data = {"key": entry_key, "check": name, "ok": True, "lines": lines[-3:], "seconds": round(seconds, 2),
            "saved": time.strftime("%Y-%m-%d %H:%M:%S")}
    handle, tmp = tempfile.mkstemp(prefix=".tmp-", dir=folder)
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        json.dump(data, out)
    os.replace(tmp, os.path.join(folder, entry_key + ".json"))


def tree_hash(root: str) -> str:
    return gitutil.working_tree_hash(root)
