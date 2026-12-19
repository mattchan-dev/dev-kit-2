"""Run PR code as the runner OS user. The supervisor (gatekeeper user) starts each check and reads its exit code itself.

`SameUser` is for development and tests on one account. `OtherUser` uses `sudo -n -u <runner>` (kit host setup writes
the sudoers rule that lets only the gatekeeper user do this). The runner gets its own copy of the candidate from a git
bundle, so nothing it writes can change the tree the supervisor hashed and signs.
"""
import os
import shutil
import subprocess
import tempfile
from typing import Dict, List, Optional

from kit import errors, queues

SAFE_PATH = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
# A proof that calls `kit ios screenshot` or `kit queue` inside the supervisor's heavy slot must see that it already
# holds one (else it waits for itself), and use the same queue folder.
QUEUE_ENV = ("KIT_QUEUE_RANK", "KIT_QUEUE_DIR", "KIT_QUEUE_LOG_DIR")
# Folders another OS user (runner, reviewer) must read go under /tmp, never the default $TMPDIR: on macOS that is the
# gatekeeper's private /var/folders/.../T (mode 700), which the other user cannot even enter.
SHARED_TMP = "/tmp"


def shared_dir(prefix: str) -> str:
    """A fresh folder under /tmp that other OS users can enter and read but not write (0755)."""
    folder = tempfile.mkdtemp(prefix=prefix, dir=SHARED_TMP)
    os.chmod(folder, 0o755)
    return folder


class SameUser:
    name = "same-user"

    def __init__(self) -> None:
        self.workdir: Optional[str] = None

    def prepare(self, bundle: str, commit: str) -> str:
        self.workdir = tempfile.mkdtemp(prefix="kit-run-")
        source = os.path.join(self.workdir, "src")
        for args in (["init", "-q", source], ["-C", source, "fetch", "-q", bundle, "+refs/*:refs/*"],
                     ["-C", source, "checkout", "-q", "--detach", commit]):
            subprocess.run(["git"] + args, check=True, capture_output=True)
        return source

    def command(self, shell_command: str) -> List[str]:
        return ["/bin/sh", "-c", shell_command]

    def env(self) -> Dict[str, str]:
        return {"PATH": os.environ.get("PATH", SAFE_PATH), "HOME": self.workdir or "/tmp", "LANG": "C.UTF-8", "KIT_ROLE": "runner",
                "KIT_CPUS": str(queues.cpus_per_heavy_slot())}

    def cleanup(self) -> None:
        if self.workdir:
            shutil.rmtree(self.workdir, ignore_errors=True)


class OtherUser(SameUser):
    def __init__(self, user: str) -> None:
        super().__init__()
        self.user = user
        self.name = user

    def _sudo(self, args: List[str], **kwargs) -> subprocess.CompletedProcess:
        return subprocess.run(["sudo", "-n", "-u", self.user, "--"] + args, capture_output=True, text=True, **kwargs)

    def prepare(self, bundle: str, commit: str) -> str:
        made = self._sudo(["mktemp", "-d", "/tmp/kit-run-XXXXXXXX"])
        if made.returncode != 0:
            raise errors.KitError("cannot start work as the runner user %s: %s" % (self.user, made.stderr.strip()[:200]))
        self.workdir = made.stdout.strip()
        source = self.workdir + "/src"
        env = ["env", "HOME=" + self.workdir, "PATH=" + SAFE_PATH, "GIT_CONFIG_NOSYSTEM=1"]
        for args in (["init", "-q", source], ["-C", source, "fetch", "-q", bundle, "+refs/*:refs/*"],
                     ["-C", source, "checkout", "-q", "--detach", commit]):
            done = self._sudo(env + ["git", "-c", "safe.directory=*"] + args)
            if done.returncode != 0:
                raise errors.KitError("the runner user could not get the candidate: %s" % done.stderr.strip()[:200])
        return source

    def command(self, shell_command: str) -> List[str]:
        passed = ["%s=%s" % (k, os.environ[k]) for k in QUEUE_ENV if os.environ.get(k)]
        return ["sudo", "-n", "-u", self.user, "--", "env", "-i", "HOME=" + (self.workdir or "/tmp"), "PATH=" + SAFE_PATH,
                "LANG=C.UTF-8", "KIT_ROLE=runner", "KIT_CPUS=%d" % queues.cpus_per_heavy_slot()] + passed + ["/bin/sh", "-c", shell_command]

    def env(self) -> Dict[str, str]:
        return {"PATH": SAFE_PATH, "LANG": "C.UTF-8"}

    def cleanup(self) -> None:
        if self.workdir:
            self._sudo(["rm", "-rf", self.workdir])


def for_host(user: Optional[str]) -> SameUser:
    """None only when the host config says `runner mode=same-user` (development and tests; no separation)."""
    if not user:
        return SameUser()
    return OtherUser(user)
