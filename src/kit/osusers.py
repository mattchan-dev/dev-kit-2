"""The one place kit asks the machine about OS users: who exists, where their home is, and whether this process is an
admin. Every other module goes through here (a test bans `pwd` and `os.geteuid` elsewhere), so no answer depends on
which users happen to exist on the machine running kit's tests.

KIT_FAKE_OS_USERS names a JSON file that replaces the machine's answers, for kit's own tests only, like
KIT_GITHUB_FAKE: {"admin": false, "users": {"kit-gatekeeper": {"uid": 601, "gid": 601, "home": "/tmp/x/gk"}}}.
A user not in that file does not exist, wherever the tests run. kit refuses the file unless the user running kit owns it
and nobody else can write it, so a stray variable cannot change who kit thinks owns a key or whether it is admin.
"""
import json
import os
import pwd
from typing import Any, Dict, NamedTuple, Optional

from kit import errors

FAKE_ENV = "KIT_FAKE_OS_USERS"


class User(NamedTuple):
    name: str
    uid: int
    gid: int
    home: str


def _fake() -> Optional[Dict[str, Any]]:
    path = os.environ.get(FAKE_ENV)
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            info = os.fstat(handle.fileno())
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise errors.KitError("%s=%s must belong to the user running kit and be writable by no one else (mode 600)"
                                      % (FAKE_ENV, path))
            return json.load(handle)
    except (OSError, ValueError) as exc:
        raise errors.KitError("%s=%s is not a readable JSON file (%s)" % (FAKE_ENV, path, exc))


def _fake_user(name: str, record: Dict[str, Any]) -> User:
    missing = [key for key in ("uid", "gid", "home") if key not in record]
    if missing:
        raise errors.KitError("%s: fake user %s has no %s" % (FAKE_ENV, name, ", ".join(missing)))
    return User(name, int(record["uid"]), int(record["gid"]), str(record["home"]))


def entry(name: Optional[str]) -> Optional[User]:
    if not name:
        return None
    fake = _fake()
    if fake is not None:
        found = fake.get("users", {}).get(name)
        return _fake_user(name, found) if found is not None else None
    try:
        record = pwd.getpwnam(name)
    except KeyError:
        return None
    return User(record.pw_name, record.pw_uid, record.pw_gid, record.pw_dir)


def home(name: Optional[str]) -> Optional[str]:
    found = entry(name)
    return found.home if found else None


def name_of(uid: int) -> str:
    fake = _fake()
    if fake is not None:
        return next((n for n, u in fake.get("users", {}).items() if _fake_user(n, u).uid == uid), str(uid))
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def is_admin() -> bool:
    fake = _fake()
    if fake is not None:
        return bool(fake.get("admin", False))
    return os.geteuid() == 0
