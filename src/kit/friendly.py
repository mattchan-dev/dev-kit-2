"""Plain-English failures: every error a command can hit becomes one clear line plus the exact command to run.

`explain` is the one place that decides the words, so every command sounds the same; its words are always scrubbed.
`report` is what every command's failure goes through: an environment problem (wrong user, missing file, network)
is one plain line; anything else is a kit bug and says so. Every failure that is not a KitError also writes its
scrubbed traceback to last-error.log (in the host's state folder, else ~/.kit), and a bug prints that traceback to
stderr when stderr is not a terminal, so launchd and systemd logs keep the real trace. KIT_DEBUG=1 raises it as is.
"""
import errno
import getpass
import os
import pwd
import shlex
import subprocess
import sys
import time
import traceback
import urllib.error
from typing import Dict, List, Optional, TextIO

from kit import errors, secretguard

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
    """The gatekeeper user, when its home holds path and it is not the current user. Never the runner or reviewer:
    those are sandbox users, and no kit command should be rerun as one."""
    me = getpass.getuser()
    name = kit_users().get("gatekeeper")
    if name and name != me and any(path == home or path.startswith(home + "/") for home in homes_of(name)):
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


def is_bug(exc: BaseException) -> bool:
    """True for an exception that no user input or host setup explains: a bug in the kit itself."""
    return not isinstance(exc, (errors.KitError, OSError, subprocess.SubprocessError))


def explain(exc: BaseException, argv: List[str], log: str = "") -> str:
    """The message for any exception, scrubbed; `argv` is the whole kit command line, so the rerun command is exact;
    `log` is where the full traceback was written ("" when it was not)."""
    text = _words(exc, argv, log)
    if log and not isinstance(exc, errors.KitError):
        text += "\nFull trace: %s" % log
    return secretguard.scrub(text)


def _words(exc: BaseException, argv: List[str], log: str) -> str:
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
    where = "The full trace is in %s; r" % log if log else "R"
    return ("internal error in kit (%s: %s). This is a kit bug, not something you passed. %sun the same command with "
            "KIT_DEBUG=1 to see the trace, and report it." % (type(exc).__name__, exc, where))


def log_dirs() -> List[str]:
    found = []
    try:
        from kit import host
        found.append(host.load().state_dir())
    except Exception:  # a broken host config must not stop the error from being written somewhere
        pass
    return found + [os.path.expanduser("~/.kit")]


def write_error_log(text: str, dirs: Optional[List[str]] = None) -> str:
    """Write text to last-error.log in the first folder this user can write (private to this user); "" if none."""
    for folder in dirs if dirs is not None else log_dirs():
        path = os.path.join(folder, "last-error.log")
        try:
            os.makedirs(folder, mode=0o700, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            return path
        except OSError:
            continue
    return ""


def report(exc: BaseException, label: str, argv: List[str], stream: Optional[TextIO] = None) -> int:
    """Print one failure the kit's way (see the module doc) and return the exit code, 1."""
    stream = stream or sys.stderr
    trace, log = "", ""
    if not isinstance(exc, errors.KitError):
        trace = secretguard.scrub("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
        log = write_error_log("%s kit %s\n%s" % (time.strftime("%Y-%m-%dT%H:%M:%S%z"), " ".join(argv), trace))
    print("kit %s: %s" % (label, explain(exc, argv, log)), file=stream)
    if trace and is_bug(exc) and not _isatty(stream):
        print(trace, end="", file=stream)
    return 1


def _isatty(stream: TextIO) -> bool:
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False
