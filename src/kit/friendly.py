"""Plain-English failures: every error a command can hit becomes one clear line plus the exact command to run.

`kit` never shows a Python traceback. `explain` is the one place that decides the words, so every command sounds the same.
Set KIT_DEBUG=1 to see the real traceback when you report a bug.
"""
import errno
import getpass
import json
import os
import pwd
import shlex
import subprocess
import urllib.error
from typing import Dict, List, Optional

from kit import errors

INSTALLED_PYZ = "/usr/local/lib/kit/kit.pyz"
SYSTEM_PREFIXES = ("/etc/", "/usr/", "/Library/", "/var/lib/", "/opt/", "/private/etc/")


def quote(words: List[str]) -> str:
    return " ".join(shlex.quote(w) for w in words)


def kit_words(argv: List[str], for_root: bool = False) -> List[str]:
    """How to start kit from another user's shell: the host's installed copy (another user can read it); for an admin on a
    host that has no install yet, the kit.pyz running now."""
    from kit import runner
    running = runner.running_pyz()
    if os.path.isfile(INSTALLED_PYZ) and not (for_root and running):
        base = ["python3", INSTALLED_PYZ]
    elif running:
        base = ["python3", running]
    else:
        base = ["kit"]
    return base + list(argv)


def rerun_command(argv: List[str], user: str = "") -> str:
    """`sudo [-u user -H] python3 /usr/local/lib/kit/kit.pyz <argv>`: the line that runs this same command as that user."""
    return quote((["sudo", "-u", user, "-H"] if user else ["sudo"]) + kit_words(argv, for_root=not user))


def kit_users() -> Dict[str, str]:
    try:
        from kit import host
        return host.load().users()
    except Exception:  # a broken host config must not hide the real problem
        return {"runner": "kit-runner", "gatekeeper": "kit-gatekeeper", "reviewer": "kit-reviewer"}


def homes_of(user: str) -> List[str]:
    try:
        return [pwd.getpwnam(user).pw_dir]
    except KeyError:
        return ["/Users/" + user, "/home/" + user]


def kit_user_owning(path: str) -> Optional[str]:
    """The kit OS user (gatekeeper, runner or reviewer) whose home holds path, when that is not the current user."""
    me = getpass.getuser()
    for name in kit_users().values():
        if name != me and any(path == home or path.startswith(home + "/") for home in homes_of(name)):
            return name
    return None


def permission_message(exc: PermissionError, argv: List[str]) -> str:
    path = os.path.abspath(exc.filename) if exc.filename and os.path.isabs(str(exc.filename)) else str(exc.filename or "")
    owner = kit_user_owning(path) if path else None
    if owner:
        return ("this command needs the %s user: it cannot open %s as %s.\nRun it as that user:\n  %s"
                % (owner, path, getpass.getuser(), rerun_command(argv, owner)))
    if path.startswith(SYSTEM_PREFIXES) and os.geteuid() != 0:
        return "this needs an admin: it cannot write %s.\nRun it with sudo:\n  %s" % (path, rerun_command(argv))
    if path:
        return ("permission denied on %s.\nSee who owns it with `ls -ld %s`, then run the command as that user "
                "(`sudo -u <owner> -H %s`)." % (path, shlex.quote(path), quote(kit_words(argv))))
    return "permission denied. Run the command as the user that owns the files it touches (`sudo -u <owner> -H %s`)." % quote(kit_words(argv))


def explain(exc: BaseException, argv: List[str]) -> str:
    """The message for any exception; `argv` is the whole kit command line, so the rerun command is exact."""
    if isinstance(exc, errors.NeedsUser):
        return "%s.\nRun it as %s:\n  %s" % (exc.why, exc.user or "an admin", rerun_command(argv, exc.user))
    if isinstance(exc, errors.KitError):
        return str(exc)
    if isinstance(exc, PermissionError):
        return permission_message(exc, argv)
    if isinstance(exc, FileNotFoundError):
        name = exc.filename if isinstance(exc.filename, str) else ""
        if name and "/" not in name:
            return "`%s` is not installed or not on your PATH. Install it, then run the same command again." % name
        return "no such file or folder: %s. Check the path, then run the same command again." % (name or exc)
    if isinstance(exc, OSError) and exc.errno == errno.EADDRINUSE:
        return "that port is already in use. Pass a free one with --port <number>, or stop the program using it."
    if isinstance(exc, (urllib.error.URLError, ConnectionError, TimeoutError)):
        return "cannot reach the network service (%s). Check your connection, then run the same command again." % getattr(exc, "reason", exc)
    if isinstance(exc, subprocess.CalledProcessError):
        return "`%s` failed (exit %s). Run it by hand to see why." % (quote([str(c) for c in exc.cmd]) if isinstance(exc.cmd, list) else exc.cmd, exc.returncode)
    if isinstance(exc, subprocess.TimeoutExpired):
        return "`%s` took longer than %s s and was stopped. Run the same command again." % (exc.cmd if isinstance(exc.cmd, str) else quote([str(c) for c in exc.cmd]), exc.timeout)
    if isinstance(exc, OSError):
        return "%s%s. Fix that, then run the same command again." % (exc.strerror or exc, " (%s)" % exc.filename if exc.filename else "")
    if isinstance(exc, (json.JSONDecodeError, ValueError, KeyError)):
        return "it hit data it cannot read (%s: %s). Check the file or setting you passed, then run the same command again." % (type(exc).__name__, exc)
    return ("something unexpected went wrong (%s: %s). Run the same command with KIT_DEBUG=1 to see the full trace, and report it."
            % (type(exc).__name__, exc))
