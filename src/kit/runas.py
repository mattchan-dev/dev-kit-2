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

from kit import errors

SAFE_PATH = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"


class SameUser:
    name = "same-user"

    def __init__(self) -> None:
        self.workdir: Optional[str] = None

    def prepare(self, bundle: str, commit: str) -> str:
        self.workdir = tempfile.mkdtemp(prefix="kit-run-")
        source = os.path.join(self.workdir, "src")
        subprocess.run(["git", "clone", "-q", bundle, source], check=True, capture_output=True)
        subprocess.run(["git", "checkout", "-q", "--detach", commit], cwd=source, check=True, capture_output=True)
        return source

    def command(self, shell_command: str) -> List[str]:
        return ["/bin/sh", "-c", shell_command]

    def env(self) -> Dict[str, str]:
        env = {"PATH": os.environ.get("PATH", SAFE_PATH), "HOME": self.workdir or "/tmp", "LANG": "C.UTF-8", "KIT_ROLE": "runner"}
        return env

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
        cloned = self._sudo(env + ["git", "-c", "safe.directory=*", "clone", "-q", bundle, source])
        if cloned.returncode != 0:
            raise errors.KitError("the runner user could not clone the candidate: %s" % cloned.stderr.strip()[:200])
        self._sudo(env + ["git", "-C", source, "checkout", "-q", "--detach", commit])
        return source

    def command(self, shell_command: str) -> List[str]:
        return ["sudo", "-n", "-u", self.user, "--", "env", "-i", "HOME=" + (self.workdir or "/tmp"), "PATH=" + SAFE_PATH,
                "LANG=C.UTF-8", "KIT_ROLE=runner", "/bin/sh", "-c", shell_command]

    def env(self) -> Dict[str, str]:
        return {"PATH": SAFE_PATH, "LANG": "C.UTF-8"}

    def cleanup(self) -> None:
        if self.workdir:
            self._sudo(["rm", "-rf", self.workdir])


def for_host(user: Optional[str]) -> SameUser:
    import getpass
    if not user or user == getpass.getuser():
        return SameUser()
    return OtherUser(user)
