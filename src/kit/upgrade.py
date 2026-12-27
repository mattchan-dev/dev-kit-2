"""`kit upgrade`: bump kit.pyz and kit.lock to another release on a branch and open a PR (judged by the old kit).

`kit upgrade --to release-N` rolls back the same way. Releases come from a source: a local folder or a URL with
`<source>/<version>/kit.pyz` and `<source>/<version>/kit.pyz.sha256` (GitHub release downloads have this shape:
https://github.com/<org>/dev-kit-2/releases/download/<version>/kit.pyz).
"""
import io
import os
import re
import urllib.request
import zipfile
from typing import List, Optional, Tuple

from kit import errors, gitutil, lockfile

PREFLIGHT_REASON = "kit version change made by `kit upgrade`; only kit.pyz and kit.lock change"
PREFLIGHT_PATHS = ["kit.pyz", "kit.lock"]


def release_number(version: str) -> int:
    match = re.match(r"release-(\d+)$", version)
    return int(match.group(1)) if match else -1


def fetch(source: str, version: str) -> bytes:
    if not source:
        raise errors.KitError("no release source: pass --source, or set `source=` in kit.lock")
    if re.match(r"https?://", source):
        base = source.rstrip("/") + "/" + version + "/"
        with urllib.request.urlopen(base + "kit.pyz", timeout=60) as response:
            data = response.read()
        try:
            with urllib.request.urlopen(base + "kit.pyz.sha256", timeout=30) as response:
                want = response.read().decode().split()[0]
        except OSError:
            want = ""
    else:
        folder = os.path.join(os.path.expanduser(source), version)
        path = os.path.join(folder, "kit.pyz")
        if not os.path.isfile(path):
            raise errors.KitError("release %s not found in %s" % (version, source))
        with open(path, "rb") as handle:
            data = handle.read()
        sha_path = path + ".sha256"
        want = open(sha_path).read().split()[0] if os.path.isfile(sha_path) else ""
    if want and lockfile.checksum(data) != "sha256:" + want.replace("sha256:", ""):
        raise errors.KitError("release %s does not match its published checksum; refusing it" % version)
    return data


def named_version(data: bytes) -> str:
    """The version a kit.pyz names for itself, read from the archive without running it."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            found = re.search(r"VERSION = ['\"]([^'\"]*)", archive.read("kit/_version.py").decode())
    except (KeyError, OSError, ValueError, zipfile.BadZipFile):
        return ""
    return found.group(1) if found else ""


def release_lines(root: str) -> List[str]:
    """PR body lines for a branch that changes the kit: a reviewer cannot hash the binary kit.pyz from the diff, so
    `kit pr` states what it found in the two files and where the published checksum is."""
    lock_path, pyz_path = os.path.join(root, "kit.lock"), os.path.join(root, "kit.pyz")
    if not os.path.isfile(lock_path) or not os.path.isfile(pyz_path):
        return []
    with open(lock_path) as handle:
        lock = lockfile.parse(handle.read())
    with open(pyz_path, "rb") as handle:
        data = handle.read()
    have, pinned, version = lockfile.checksum(data), lock.get("checksum", ""), lock.get("version", "")
    named = named_version(data)
    lines = ["## Kit release (read by `kit pr` from this branch's kit.pyz and kit.lock)", "",
             "- kit.pyz is %s, %s" % (have, "the checksum kit.lock pins" if have == pinned
                                      else "which does NOT match kit.lock (%s)" % (pinned or "no checksum")),
             "- kit.pyz names itself %s, %s" % (named or "nothing", "the version kit.lock pins" if named and named == version
                                                else "which does NOT match kit.lock (%s)" % (version or "no version"))]
    source = lock.get("source", "")
    if re.match(r"https?://", source) and version:
        lines.append("- published checksum to compare: %s/%s/kit.pyz.sha256" % (source.rstrip("/"), version))
    return lines + [""]


def latest(source: str) -> str:
    if source and not re.match(r"https?://", source):
        found = [d for d in os.listdir(os.path.expanduser(source)) if release_number(d) >= 0]
        if found:
            return max(found, key=release_number)
    raise errors.KitError("cannot tell the latest release from %s; pass --to release-N" % (source or "no source"))


def prepare(root: str, to: Optional[str], source: Optional[str]) -> Tuple[str, str, str]:
    """Write kit.pyz and kit.lock for the new version on a new branch and commit. Returns (version, branch, summary)."""
    lock_path = os.path.join(root, "kit.lock")
    lock = lockfile.parse(open(lock_path).read() if os.path.isfile(lock_path) else "")
    source = source or os.environ.get("KIT_RELEASES") or lock.get("source", "")
    version = to or latest(source)
    current = lock.get("version", "")
    if version == current:
        raise errors.KitError("already on %s" % version)
    data = fetch(source, version)
    word = "Roll back" if 0 <= release_number(version) < release_number(current) else "Upgrade"
    branch = "kit/%s-%s" % ("rollback" if word == "Roll back" else "upgrade", version)
    gitutil.run(["checkout", "-q", "-b", branch], cwd=root)
    with open(os.path.join(root, "kit.pyz"), "wb") as handle:
        handle.write(data)
    lock.update({"version": version, "checksum": lockfile.checksum(data)})
    if source and not lock.get("source"):
        lock["source"] = source if re.match(r"https?://", source) else ""
    with open(lock_path, "w") as handle:
        handle.write(lockfile.render(lock))
    gitutil.run(["add", "kit.pyz", "kit.lock"], cwd=root)
    summary = "%s the kit from %s to %s" % (word, current or "none", version)
    gitutil.run(["commit", "-q", "-m", summary], cwd=root)
    return version, branch, summary
