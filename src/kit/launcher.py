"""The installed launcher (/usr/local/lib/kit/kit.pyz): root-owned, so no job replaces it. Jobs hand over to each repo's
pinned kit, so an old launcher is only a warning in `kit host check`, with the line an admin runs to update it:
`sudo kit host update-launcher` copies the pinned kit.pyz from the poll's own state clone (checksum-checked, no download),
and the long line (curl, then the same checks) stays as the by-hand fallback."""
import contextlib
import io
import os
import re
import shlex
import time
import zipfile
from typing import Dict, List, NamedTuple, Optional, Tuple

from kit import errors, gitutil, host as hostmod, lockfile, osusers, runner

SHA256_CHECK = "python3 -c 'import hashlib,sys; sys.exit(hashlib.sha256(open(sys.argv[1],\"rb\").read()).hexdigest() != sys.argv[2])'"

PLAIN_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SHA256_HEX = re.compile(r"[0-9a-f]{64}")


def install_command(lock: Dict[str, str], installed: str) -> str:
    """What an admin runs to put the pinned kit at the launcher's path: download into a fresh private folder (mktemp -d,
    so no other user can swap the file between the check and the install), check the checksum, install beside the
    launcher, check that copy, then move it over the launcher, so a failed check never leaves a bad launcher. Empty when
    kit.lock names no source, or a version or checksum that is not plain: values from main must not become options of
    the admin's commands."""
    raw_version = lock.get("version", "")
    raw_sha = lock.get("checksum", "").split(":", 1)[-1]
    if not PLAIN_VERSION.fullmatch(raw_version) or not SHA256_HEX.fullmatch(raw_sha):
        return ""
    version = shlex.quote(raw_version)
    source = lock.get("source", "").rstrip("/")
    sha = shlex.quote(raw_sha)
    if re.match(r"https?://", source):
        fetch = "curl -fsSL -o \"$d/kit.pyz\" %s" % shlex.quote("%s/%s/kit.pyz" % (source, raw_version))
    elif source:
        fetch = "cp -- %s \"$d/kit.pyz\"" % shlex.quote(os.path.join(source, raw_version, "kit.pyz"))
    else:
        return ""
    target = shlex.quote(installed)
    staged = shlex.quote(installed + ".new")
    steps = ["d=$(mktemp -d)", "trap 'rm -rf \"$d\"' EXIT", fetch, "%s \"$d/kit.pyz\" %s" % (SHA256_CHECK, sha),
             "sudo install -m 755 \"$d/kit.pyz\" %s" % staged, "%s %s %s" % (SHA256_CHECK, staged, sha),
             "sudo mv -f %s %s" % (staged, target), "echo installed"]
    return "(%s)" % " && ".join(steps)


class Comparison:
    """The launcher against every host repo's pin, from the poll's state clones: the problem lines, the repos whose pin
    differs, every pin read, and the repos whose pin is not known."""

    def __init__(self) -> None:
        self.out: List[str] = []
        self.differ: List[Tuple[str, Dict[str, str], bytes]] = []
        self.every_pin: List[Tuple[str, Dict[str, str]]] = []
        self.unknown: List[str] = []
        self.checked_at: Optional[float] = None

    def pins(self) -> str:
        return ", ".join("%s pins %s" % (name, lock.get("version", "?")) for name, lock in self.every_pin)


def fetched_at(repo_dir: str) -> Optional[float]:
    for name in ("FETCH_HEAD", os.path.join(".git", "FETCH_HEAD")):
        try:
            return os.path.getmtime(os.path.join(repo_dir, name))
        except OSError:
            continue
    return None


def state_clones(host: hostmod.Host) -> List[str]:
    return [os.path.join(host.state_dir(), runner.slug(row.name), "repo") for row in host.repos()]


def reading_as_gatekeeper(host: hostmod.Host):
    """An admin reads the state clones as the gatekeeper that owns them (git refuses them to root, and must not run as
    root on a repo another user controls). The bytes and kit.lock come back to the admin; the checksum catches a damaged
    copy, and the trust rests on the gatekeeper picking the pin, as its poll already does for every job."""
    if not osusers.is_admin():
        return contextlib.nullcontext()
    gatekeeper = host.users()["gatekeeper"]
    return contextlib.nullcontext() if osusers.name_of(os.getuid()) == gatekeeper else gitutil.as_user(gatekeeper)


def compare(host: hostmod.Host, mine: str) -> Comparison:
    with reading_as_gatekeeper(host):
        return read_pins(host, mine)


def read_pins(host: hostmod.Host, mine: str) -> Comparison:
    found = Comparison()
    for row in host.repos():
        found.unknown.append(row.name)
        repo_dir = os.path.join(host.state_dir(), runner.slug(row.name), "repo")
        if os.path.isdir(repo_dir) and not os.access(repo_dir, os.R_OK | os.X_OK):
            found.out.append("cannot read %s's state clone (%s) as this user; run `kit host check` as the gatekeeper user to compare "
                             "the launcher with its pinned kit" % (row.name, repo_dir))
            continue
        try:
            pinned = runner.pinned_for_repo(host, row)
        except errors.KitError as exc:
            found.out.append("the kit %s pins cannot be run: %s" % (row.name, exc))
            continue
        except OSError as exc:
            found.out.append("cannot read the kit %s pins: %s" % (row.name, exc))
            continue
        if not pinned and os.path.isdir(repo_dir) and gitutil.run(["rev-parse", "--git-dir"], cwd=repo_dir, check=False).returncode:
            found.out.append("git could not read %s's state clone (%s) as this user (git refuses a clone another user owns); run "
                             "`kit host check` as the gatekeeper user to compare the launcher with its pinned kit" % (row.name, repo_dir))
            continue
        if pinned or os.path.isdir(repo_dir):
            found.unknown.pop()
        when = fetched_at(repo_dir)
        if when and (found.checked_at is None or when < found.checked_at):
            found.checked_at = when
        if pinned:
            found.every_pin.append((row.name, pinned[0]))
            if pinned[0]["checksum"] != mine:
                found.differ.append((row.name, pinned[0], pinned[1]))
    return found


def own_checksum(installed: str) -> Optional[str]:
    try:
        with open(installed, "rb") as handle:
            return lockfile.checksum(handle.read())
    except OSError:
        return None


UPDATE_COMMAND = "sudo python3 %s host update-launcher"


class LauncherUpdate(NamedTuple):
    source: Optional[Tuple[Dict[str, str], bytes]]
    why: str
    current: bool = False


def update_source(host: hostmod.Host, installed: str) -> LauncherUpdate:
    """The pinned kit to put at the launcher's path, or None and why not (current when the launcher already is the kit
    every repo pins). Only when every host repo's pin is known and is the same kit, and that kit follows only pins the
    gate let through, the same rules as the install line."""
    mine = own_checksum(installed) or ""
    found = compare(host, mine)
    if found.out:
        return LauncherUpdate(None, found.out[0])
    if not found.every_pin and not found.unknown:
        return LauncherUpdate(None, "this host serves no repo (no `repo` row in %s)" % hostmod.config_path())
    if found.unknown:
        return LauncherUpdate(None, "what %s pins is not known yet (not polled yet, or not readable); wait for the next poll"
                              % ", ".join(found.unknown))
    if len({lock["checksum"] for _, lock in found.every_pin}) > 1:
        return LauncherUpdate(None, "the repos pin different kits (%s); pick the release you trust and install it from its "
                              "release page" % found.pins())
    if not found.differ:
        return LauncherUpdate(None, "%s is already %s, the kit every repo pins" % (installed, found.every_pin[0][1].get("version", "?")),
                              current=True)
    _, lock, data = found.differ[0]
    if not runner.follows_only_certified_pins(data):
        return LauncherUpdate(None, "%s predates following only a kit the gate let through: as the launcher it would follow "
                              "kit.lock at main's tip, so it is not installed" % lock.get("version", "?"))
    return LauncherUpdate((lock, data), "")


def has_setup(data: bytes) -> bool:
    """Whether a kit.pyz has `kit setup` (release 9 on), so putting it at the launcher keeps the guided setup."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return "kit/setupcmd.py" in archive.namelist()
    except zipfile.BadZipFile:
        return False


def install_bytes(installed: str, data: bytes, checksum: str) -> None:
    """Write data beside the launcher (a fresh file, never through a link), check it, then move it over the launcher,
    so a failed write or check never leaves a bad launcher."""
    if lockfile.checksum(data) != checksum:
        raise errors.KitError("the pinned kit does not match its checksum in kit.lock; nothing installed")
    folder = os.path.dirname(os.path.abspath(installed))
    os.makedirs(folder, exist_ok=True)
    staged = installed + ".new"
    if os.path.lexists(staged):
        os.unlink(staged)
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o755)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(staged, 0o755)
        if own_checksum(staged) != checksum:
            raise errors.KitError("the copy at %s does not match the checksum; the launcher is unchanged" % staged)
        os.replace(staged, installed)
    finally:
        if os.path.lexists(staged):
            os.unlink(staged)


def version_of(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            text = archive.read("kit/_version.py").decode()
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, ValueError):
        return "?"
    found = re.search(r"VERSION = ['\"]([^'\"]+)['\"]", text)
    return found.group(1) if found else "?"


def status_line(host: hostmod.Host, installed: str, now: Optional[float] = None, found: Optional[Comparison] = None) -> str:
    """One line `kit host check` always prints, so a launcher that is behind is never silent: which kit the launcher
    is, which kit the repos pin, and how old that knowledge is (the poll fetches main every few minutes)."""
    try:
        with open(installed, "rb") as handle:
            data = handle.read()
    except OSError:
        return "no launcher at %s; install one with `sudo python3 kit.pyz host setup --apply`" % installed
    found = found or compare(host, lockfile.checksum(data))
    mine = version_of(data)
    age = ""
    if found.checked_at:
        age = " (main as the poll last fetched it, %d min ago)" % max(0, ((now or time.time()) - found.checked_at) // 60)
    if found.out:
        return "launcher %s is %s; the repos' pins cannot be read here (%s)" % (installed, mine, found.out[0])
    if not found.every_pin:
        return "launcher %s is %s; no repo's pin is known yet, so there is nothing to compare%s" % (installed, mine, age)
    if not found.differ:
        return "launcher %s is %s, the kit every repo pins%s" % (installed, mine, age)
    return "launcher %s is %s, but %s%s; update it with: %s" % (installed, mine, found.pins(), age, UPDATE_COMMAND % installed)


def warnings(host: hostmod.Host, installed: str, found: Optional[Comparison] = None) -> List[str]:
    """One warning per repo whose pinned kit is not the launcher, or cannot be read or run. The install line is printed
    only when every repo's pin is known and the same kit: the launcher runs the sweep and the audit for all of them,
    including the repos that pin the launcher's own kit."""
    if not os.path.isfile(installed):
        return []
    mine = own_checksum(installed)
    if mine is None:
        return []
    found = found or compare(host, mine)
    out, differ, every_pin, unknown = found.out, found.differ, found.every_pin, found.unknown
    if not differ:
        return out
    pins = found.pins()
    if len({lock["checksum"] for _, lock in every_pin}) > 1:
        return out + ["%s is not the kit the repos pin, and they disagree (%s). The nightly, release run, maintenance and "
                      "dashboard hand over to each repo's pinned kit, but the sweep and the audit still run this old launcher "
                      "for every repo. Pick the release you trust and install it from its release page; no install line is "
                      "printed."
                      % (installed, pins)]
    name, lock, data = differ[0]
    if unknown:
        return out + ["%s is not %s (%s). The nightly, release run, maintenance and dashboard hand over to the pinned kit, but "
                      "the sweep and the audit still run this old launcher for every repo, and what %s pins is not known "
                      "(not readable, or not polled yet), so no install line is printed." % (installed, lock.get("version", "?"), pins, ", ".join(unknown))]
    if not runner.follows_only_certified_pins(data):
        return out + ["%s is not %s (%s), but that kit predates following only a kit the gate let through: as the launcher it "
                      "would follow kit.lock at main's tip, so no install line is printed. Jobs run this launcher meanwhile."
                      % (installed, lock.get("version", "?"), pins)]
    update = UPDATE_COMMAND % installed
    line = install_command(lock, installed)
    if not line:
        return out + ["%s is not %s (%s). The nightly, release run, maintenance and dashboard hand over to the pinned kit, but "
                      "the sweep and the audit still run this old launcher, so update it. That kit was chosen by whoever merged "
                      "to main, and this check does not review it; read the release first. To update the launcher, an admin "
                      "runs:\n  %s\nkit.lock names no source, or a version or checksum that is not plain, so there is no "
                      "by-hand download line." % (installed, lock.get("version", "?"), pins, update)]
    return out + ["%s is not %s (%s). The nightly, release run, maintenance and dashboard hand over to the pinned kit, but "
                  "the sweep and the audit still run this old launcher, so update it. That kit was chosen by whoever merged "
                  "to main, and this check does not review it; read the release first. To update the launcher, an admin "
                  "runs:\n  %s\nor, by hand (downloads the same kit and checks it):\n  %s"
                  % (installed, lock.get("version", "?"), pins, update, line)]
