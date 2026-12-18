"""The installed launcher (/usr/local/lib/kit/kit.pyz): root-owned, so no job replaces it. Jobs hand over to each repo's
pinned kit, so an old launcher is only a warning in `kit host check`, with the line an admin runs to update it."""
import os
import re
import shlex
from typing import Dict, List

from kit import errors, gitutil, host as hostmod, lockfile, runner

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
    github_release = re.match(r"https://github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)/releases/download$", source)
    if github_release:
        fetch = "gh release download -R %s -p kit.pyz -D \"$d\" -- %s" % (shlex.quote(github_release.group(1)), version)
    elif re.match(r"https?://", source):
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


def warnings(host: hostmod.Host, installed: str) -> List[str]:
    """One warning per repo whose pinned kit is not the launcher, or cannot be read or run. The install line is printed
    only when every repo's pin is known and the same kit: the launcher runs the sweep and the audit for all of them,
    including the repos that pin the launcher's own kit."""
    if not os.path.isfile(installed):
        return []
    try:
        with open(installed, "rb") as handle:
            mine = lockfile.checksum(handle.read())
    except OSError:
        return []
    out, differ, every_pin, unknown = [], [], [], []
    for row in host.repos():
        unknown.append(row.name)
        repo_dir = os.path.join(host.state_dir(), runner.slug(row.name), "repo")
        if os.path.isdir(repo_dir) and not os.access(repo_dir, os.R_OK | os.X_OK):
            out.append("cannot read %s's state clone (%s) as this user; run `kit host check` as the gatekeeper user to compare "
                       "the launcher with its pinned kit" % (row.name, repo_dir))
            continue
        try:
            pinned = runner.pinned_for_repo(host, row)
        except errors.KitError as exc:
            out.append("the kit %s pins cannot be run: %s" % (row.name, exc))
            continue
        except OSError as exc:
            out.append("cannot read the kit %s pins: %s" % (row.name, exc))
            continue
        if not pinned and os.path.isdir(repo_dir) and gitutil.run(["rev-parse", "--git-dir"], cwd=repo_dir, check=False).returncode:
            out.append("git could not read %s's state clone (%s) as this user (git refuses a clone another user owns); run "
                       "`kit host check` as the gatekeeper user to compare the launcher with its pinned kit" % (row.name, repo_dir))
            continue
        if pinned or os.path.isdir(repo_dir):
            unknown.pop()
        if pinned:
            every_pin.append((row.name, pinned[0]))
            if pinned[0]["checksum"] != mine:
                differ.append((row.name, pinned[0], pinned[1]))
    if not differ:
        return out
    pins = ", ".join("%s pins %s" % (name, lock.get("version", "?")) for name, lock in every_pin)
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
    line = install_command(lock, installed)
    if not line:
        return out + ["%s is not %s (%s). The nightly, release run, maintenance and dashboard hand over to the pinned kit, but "
                      "the sweep and the audit still run this old launcher, so update it. kit.lock names no source, or a "
                      "version or checksum that is not plain, so no install line is printed." % (installed, lock.get("version", "?"), pins)]
    return out + ["%s is not %s (%s). The nightly, release run, maintenance and dashboard hand over to the pinned kit, but "
                  "the sweep and the audit still run this old launcher, so update it. That kit was chosen by whoever merged "
                  "to main, and this check does not review it; read the release first. To update the launcher, an admin "
                  "runs:\n  %s"
                  % (installed, lock.get("version", "?"), pins, line)]
