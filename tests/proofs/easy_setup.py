"""Proof for "one-command setup": what a new person or a new machine sees, run as they would run it, in a sandbox with a
fake GitHub. install.sh (from a release) checks the download and puts the kit and a `kit` command in place; `kit setup
status` names every gap with its next command; the feature tour turns on what fits and writes each line into
kit-settings once; after a new kit is pinned on main, `kit host check` says the launcher is behind and `kit host
update-launcher` puts the pinned kit there with no download. Writes $KIT_EVIDENCE_DIR/easy-setup.log."""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import Sandbox, pyz
from test_pinned_kit import pin

from kit import features, host as hostmod, installer, launcher, lockfile


def main() -> int:
    out_dir = os.environ.get("KIT_EVIDENCE_DIR") or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    log, checks = [], []
    work = tempfile.mkdtemp()

    served = os.path.join(work, "served.pyz")
    shutil.copy(pyz("release-2"), served)
    with open(served, "rb") as handle:
        sha = "sha256:" + hashlib.sha256(handle.read()).hexdigest()
    fake_bin = os.path.join(work, "bin")
    os.makedirs(fake_bin)
    for name, body in (("curl", 'out=""; while [ $# -gt 0 ]; do [ "$1" = -o ] && { out=$2; shift; }; shift; done; cp %s "$out"' % served),
                       ("sudo", 'exec "$@"')):
        with open(os.path.join(fake_bin, name), "w") as handle:
            handle.write("#!/bin/sh\n" + body + "\n")
        os.chmod(os.path.join(fake_bin, name), 0o755)
    launcher_path = os.path.join(work, "lib", "kit.pyz")
    env = dict(os.environ, PATH=fake_bin + os.pathsep + os.environ["PATH"], KIT_LAUNCHER=launcher_path,
               KIT_BIN=os.path.join(work, "usr-bin"), KIT_NO_SETUP="1")
    script = installer.script("release-2", sha, "org/dev-kit-2")
    proc = subprocess.run(["sh", "-c", script], env=env, capture_output=True, text=True)
    log += ["$ curl -fsSL https://github.com/org/dev-kit-2/releases/latest/download/install.sh | sh   (exit %d)" % proc.returncode,
            proc.stdout + proc.stderr]
    checks.append(("install.sh installs the checked kit and a kit command", proc.returncode == 0 and os.path.isfile(launcher_path)
                   and os.path.isfile(os.path.join(work, "usr-bin", "kit"))))
    bad = subprocess.run(["sh", "-c", installer.script("release-2", "sha256:" + "0" * 64, "org/dev-kit-2")],
                         env=dict(env, KIT_LAUNCHER=os.path.join(work, "other", "kit.pyz")), capture_output=True, text=True)
    log += ["$ the same with a download that does not match its sha256   (exit %d)" % bad.returncode, bad.stdout + bad.stderr]
    checks.append(("a download that fails its sha256 installs nothing", bad.returncode != 0
                   and not os.path.exists(os.path.join(work, "other", "kit.pyz"))))

    sb = Sandbox()
    try:
        status = sb.kit_run(["setup", "status", "--offline"], sb.agent, "agent", check=False)
        log += ["$ kit setup status --offline   (in the agent's clone; exit %d)" % status.returncode, status.stdout + status.stderr]
        checks.append(("setup status names each gap with its next command", "next: " in status.stdout and "Project:" in status.stdout))

        answers = []
        settings_path = os.path.join(sb.agent, "kit-settings")
        with open(settings_path) as handle:
            before = handle.read()
        said = []
        turned_on, left = features.tour(sb.agent, lambda q, fit: answers.append((q, fit)) or fit, say=said.append)
        features.tour(sb.agent, lambda q, fit: fit, say=lambda line: None)
        with open(settings_path) as handle:
            after = handle.read()
        log += ["$ kit setup features   (each question answered with the kit's own guess)"] + said + [
            "", "turned on: %s; left off: %s" % (", ".join(turned_on), ", ".join(left)),
            "lines added to kit-settings:"] + [line for line in after.splitlines() if line not in before.splitlines()]
        added = [line for line in after.splitlines() if line not in before.splitlines()]
        checks.append(("the tour adds each yes once", bool(added) and len(added) == len(set(added))))

        installed = os.path.join(sb.dir, "launcher", "kit.pyz")
        os.makedirs(os.path.dirname(installed))
        shutil.copy(pyz("release-2"), installed)
        with mock.patch.dict(os.environ, {"KIT_HOST_CONFIG": sb.hosts["wsl-a"]}):
            pin(sb, "release-1", source="https://github.com/org/kit/releases/download")
            sb.poll()
            host = hostmod.load()
            line = launcher.status_line(host, installed)
            log += ["$ kit host check   (the launcher line, after main pins release-1)", "INFO " + line]
            checks.append(("host check says the launcher is behind and how to update it", "host update-launcher" in line))
            update = sb.kit_run(["host", "update-launcher", "--path", installed, "--dry-run"], sb.dir, "kit-gatekeeper[bot]", check=False)
            log += ["$ sudo kit host update-launcher --dry-run", update.stdout + update.stderr]
            (lock, data), _ = launcher.update_source(host, installed)
            launcher.install_bytes(installed, data, lock["checksum"])
            with open(installed, "rb") as handle:
                now = lockfile.checksum(handle.read())
            after_line = launcher.status_line(host, installed)
            log += ["$ sudo kit host update-launcher", "installed %s at the launcher path" % lock.get("version"), "INFO " + after_line]
            checks.append(("update-launcher installs the pinned kit with no download", now == lock["checksum"]
                           and "the kit every repo pins" in after_line))
    finally:
        sb.cleanup()
        shutil.rmtree(work, ignore_errors=True)
    log += [""] + ["%s: %s" % ("PASS" if ok else "FAIL", name) for name, ok in checks]
    with open(os.path.join(out_dir, "easy-setup.log"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(log) + "\n")
    print("\n".join("%s: %s" % ("PASS" if ok else "FAIL", name) for name, ok in checks))
    return 0 if all(ok for _, ok in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
