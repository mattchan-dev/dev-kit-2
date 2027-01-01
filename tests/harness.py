"""A whole sandbox on one machine: a fake GitHub (JSON state + bare repos), the Owner's clone, an agent clone in a
fork, and a Runner host config for the Gatekeeper. Tests drive the real kit.pyz as separate processes."""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from typing import Dict, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from kit import preflight
from trace_env import outer_env, python_path

PIXEL_PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGOoBwAAgQCA05RTSgAAAABJRU5ErkJggg==")
WRITE_SCREENSHOT = """printf '%s' > "$KIT_EVIDENCE_DIR/screen.png" """ % "".join("\\%03o" % byte for byte in PIXEL_PNG)

_BUILT: Dict[str, str] = {}
# Under /tmp, not $TMPDIR: on macOS that is private to this user, and the sandbox runner user (nobody) must read it.
BUILD_DIR = tempfile.mkdtemp(prefix="kit-build-", dir="/tmp")

PRE_RECEIVE = """#!/bin/sh
# fake GitHub write access: only the Owner and the Gatekeeper App may write to this repo
case "${KIT_FAKE_PUSHER:-unknown}" in
  owner|"kit-gatekeeper[bot]") ;;
  *) echo "denied: ${KIT_FAKE_PUSHER:-unknown} has no write access to this repo" >&2; exit 1 ;;
esac
"""
POST_RECEIVE = """#!/bin/sh
while read old new ref; do echo "$new ${KIT_FAKE_PUSHER:-unknown}" >> kit-pushes.log; done
"""
SETTINGS = """role     owner       github=owner
role     agent       github=agent
role     gatekeeper  app=kit-gatekeeper  can-write=main
target   main        check=full-check
check    unit        run="sh tests/run.sh"  queue=standard
suite    app         folders=app/
forbid   "console.log"  in=app/  msg="use the logger; logs are scrubbed"
no-skip  in=app/
also-update docs/API.md  when=app/api/
option   repo  org/app
"""



KIT_USERS = {"runner": "kit-runner", "gatekeeper": "kit-gatekeeper", "reviewer": "kit-reviewer"}


def fake_os_users(folder: str, users: Optional[Dict[str, str]] = None, admin: bool = False) -> Dict[str, str]:
    """Env that makes kit see only these OS users (name -> home; default: the three kit users with homes under
    folder/home) and admin rights only when asked, so a test gets the same answer on any machine, whoever runs it and
    whichever real users exist there. Merge it into a subprocess env, or into os.environ with mock.patch.dict."""
    homes = users if users is not None else {name: os.path.join(folder, "home", name) for name in KIT_USERS.values()}
    path = os.path.join(folder, "fake-os-users.json")
    write_owner_only(path, json.dumps({"admin": admin, "users": {name: {"uid": 60000 + i, "gid": 60000 + i, "home": home}
                                                                 for i, (name, home) in enumerate(sorted(homes.items()))}}))
    return {"KIT_FAKE_OS_USERS": path}


def other_owner_bin(folder: str, sudo_log: str) -> str:
    """A git that refuses every repo while KIT_TEST_OTHER_OWNER is set, as git refuses a clone another user owns, and a
    sudo that runs its command without that variable, standing in for git then running as the clone's owner."""
    path = os.path.join(folder, "other-owner-bin")
    os.makedirs(path)
    scripts = {"git": '#!/bin/sh\nif [ -n "${KIT_TEST_OTHER_OWNER:-}" ]; then\n  echo "fatal: detected dubious ownership in repository" >&2\n'
                      '  exit 128\nfi\nexec %s "$@"\n' % shutil.which("git"),
               "sudo": '#!/bin/sh\necho "sudo $*" >> %s\nwhile [ "$1" != -- ]; do shift; done; shift\nunset KIT_TEST_OTHER_OWNER\n'
                       'exec "$@"\n' % sudo_log}
    for name, text in scripts.items():
        with open(os.path.join(path, name), "w") as handle:
            handle.write(text)
        os.chmod(os.path.join(path, name), 0o755)
    return path


def write_owner_only(path: str, text: str) -> None:
    """Mode 0600 whatever the umask: kit refuses a KIT_FAKE_OS_USERS file that others can write."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)


def pyz(version: str = "release-1") -> str:
    if version not in _BUILT:
        out = os.path.join(BUILD_DIR, version, "kit.pyz")
        subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "build_pyz.py"), "--version", version, "--out", out],
                       check=True, capture_output=True)
        with open(out, "rb") as handle:
            import hashlib
            digest = hashlib.sha256(handle.read()).hexdigest()
        tmp = "%s.sha256.%d.tmp" % (out, os.getpid())
        with open(tmp, "w") as sha:
            sha.write(digest + "\n")
        os.replace(tmp, out + ".sha256")
        _BUILT[version] = out
    return _BUILT[version]


def can_sudo_nobody() -> bool:
    try:
        return subprocess.run(["sudo", "-n", "-u", "nobody", "true"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def require_sudo_nobody(test: unittest.TestCase) -> None:
    """Tests that run PR code as another OS user need `sudo -n -u nobody` (GitHub Actions and the box have it). Fails on
    GitHub Actions without it; skips elsewhere, such as the Runner's own unprivileged user, which has no sudo by design."""
    if can_sudo_nobody():
        return
    if os.environ.get("GITHUB_ACTIONS"):
        test.fail("this test needs `sudo -n -u nobody` to run PR code as a separate OS user")
    raise unittest.SkipTest("needs `sudo -n -u nobody`, which this user does not have")


def git(args: List[str], cwd: str, env: Optional[Dict[str, str]] = None, check: bool = True) -> str:
    full = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
                GIT_COMMITTER_EMAIL="t@example.invalid")
    full.update(env or {})
    proc = subprocess.run(["git"] + args, cwd=cwd, env=full, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc.stdout.strip()


DEFAULT_MARKS = {preflight.FEATURE_PROOF: "%s: skipped: no feature in this test PR" % preflight.FEATURE_PROOF}


class Sandbox:
    def __init__(self, runner_user: Optional[str] = None, host_name: str = "wsl-a", version: str = "release-1",
                 extra_settings: str = "", extra_files: Optional[Dict[str, str]] = None,
                 install_args: Tuple[str, ...] = ()):
        self.dir = tempfile.mkdtemp(prefix="kit-sandbox-", dir="/tmp")
        os.chmod(self.dir, 0o755)
        self.version = version
        self.kit = pyz(version)
        self.base = os.path.join(self.dir, "github", "org", "app.git")
        self.fork = os.path.join(self.dir, "github", "agent", "app.git")
        self.state = os.path.join(self.dir, "github", "state.json")
        os.makedirs(os.path.dirname(self.fork))
        git(["init", "-q", "--bare", "-b", "main", self.base], self.dir)
        for name, text in (("pre-receive", PRE_RECEIVE), ("post-receive", POST_RECEIVE)):
            path = os.path.join(self.base, "hooks", name)
            with open(path, "w") as handle:
                handle.write(text)
            os.chmod(path, 0o755)
        with open(self.state, "w") as handle:
            json.dump({"repos": {"org/app": {"path": self.base, "collaborators": [
                {"login": "owner", "permission": "admin"}, {"login": "agent", "permission": "read"}],
                "deploy_keys": [], "apps": [{"slug": "kit-gatekeeper", "permissions": {"contents": "write"}}]}},
                "forks": {"agent:org/app": self.fork}}, handle)
        self.keys: Dict[str, str] = {}
        self.hosts: Dict[str, str] = {}
        self.add_host(host_name, runner_user)
        self.owner = os.path.join(self.dir, "owner-clone")
        git(["clone", "-q", self.base, self.owner], self.dir)
        self._bootstrap(extra_settings, extra_files or {}, install_args)
        git(["clone", "-q", "--bare", self.base, self.fork], self.dir)
        self.agent = os.path.join(self.dir, "agent-clone")
        git(["clone", "-q", self.fork, self.agent], self.dir)
        git(["remote", "add", "upstream", self.base], self.agent)
        git(["fetch", "-q", "upstream"], self.agent)

    def add_host(self, name: str, runner_user: Optional[str] = None) -> str:
        home = os.path.join(self.dir, "hosts", name)
        keydir = os.path.join(home, "signing")
        os.makedirs(keydir)
        os.chmod(keydir, 0o700)
        key = os.path.join(keydir, "kit_signing_ed25519")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
        with open(key + ".pub") as handle:
            self.keys[name] = " ".join(handle.read().split()[:2])
        config = os.path.join(home, "host")
        # Names no real account has: the kit's main-clone guard lets the host's own runner and gatekeeper users through,
        # so a sandbox named after the real "kit-runner" would stop refusing when the tests run as that user.
        users = "users runner=%s gatekeeper=kit-test-gatekeeper reviewer=kit-test-reviewer\n" % (runner_user or "kit-test-runner")
        if not runner_user:
            users += "runner mode=same-user\n"
        with open(config, "w") as handle:
            handle.write("host name=%s\n%ssigning key=%s\nstate dir=%s\nrepo org/app target=main\n" % (name, users, key, os.path.join(home, "state")))
        self.hosts[name] = config
        return config

    def env(self, actor: str, host: Optional[str] = None, **extra: str) -> Dict[str, str]:
        # Nothing from the outer run leaks in: a kit that runs these tests (the Runner sets KIT_ROLE and more) must not
        # change what the sandboxed kit does.
        env = outer_env()
        for key in ("CI", "GITHUB_ACTIONS", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "PYTHONDONTWRITEBYTECODE"):
            env.pop(key, None)
        env.update(KIT_GITHUB_FAKE=self.state, KIT_GITHUB_ACTOR=actor, KIT_QUEUE_DIR=os.path.join(self.dir, "queues"),
                   KIT_QUEUE_LOG_DIR=os.path.join(self.dir, "queue-logs"), KIT_FAKE_PUSHER=actor, KIT_TODAY="2026-12-10",
                   KIT_HOST_CONFIG=self.hosts[host or next(iter(self.hosts))], KIT_QUEUE_HEAVY_SLOTS="1", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        env.update(extra)
        return env

    def kit_run(self, args: List[str], cwd: str, actor: str, host: Optional[str] = None, check: bool = True, kit: Optional[str] = None,
                **extra: str) -> subprocess.CompletedProcess:
        proc = subprocess.run([sys.executable, kit or self.kit] + args, cwd=cwd, env=self.env(actor, host, **extra),
                              capture_output=True, text=True, timeout=300)
        if check and proc.returncode != 0:
            raise AssertionError("kit %s failed (%d):\n%s\n%s" % (" ".join(args), proc.returncode, proc.stdout, proc.stderr))
        return proc

    def lock_text(self, version: Optional[str] = None, kit_path: Optional[str] = None) -> str:
        import hashlib
        with open(kit_path or self.kit, "rb") as handle:
            checksum = "sha256:" + hashlib.sha256(handle.read()).hexdigest()
        lines = ["version=%s" % (version or self.version), "checksum=%s" % checksum]
        lines += ["host-key.%s=%s" % (name, key) for name, key in sorted(self.keys.items())]
        return "\n".join(lines) + "\n"

    def write(self, root: str, path: str, text: str) -> None:
        full = os.path.join(root, path)
        os.makedirs(os.path.dirname(full) or ".", exist_ok=True)
        with open(full, "w") as handle:
            handle.write(text)

    def _bootstrap(self, extra_settings: str, extra_files: Dict[str, str], install_args: Tuple[str, ...]) -> None:
        self.write(self.owner, "app/main.py", "print('hello')\n")
        self.write(self.owner, "tests/run.sh", "#!/bin/sh\npython3 app/main.py >/dev/null && echo tests passed\n")
        self.write(self.owner, "docs/API.md", "# API\n")
        git(["add", "-A"], self.owner)
        git(["commit", "-q", "-m", "app before the kit"], self.owner)
        self.kit_run(["install", "--no-commit", "--owner", "owner", "--agent", "agent"] + list(install_args), self.owner, "owner")
        self.write(self.owner, "kit-settings", SETTINGS + extra_settings)
        self.write(self.owner, "kit.lock", self.lock_text())
        for path, text in extra_files.items():
            self.write(self.owner, path, text)
        git(["add", "-A"], self.owner)
        git(["commit", "-q", "-m", "Install the kit (first release: the Owner's manual merge)"], self.owner)
        git(["push", "-q", "origin", "HEAD:main"], self.owner, env={"KIT_FAKE_PUSHER": "owner"})

    def add_second_key_to_lock(self) -> None:
        git(["pull", "-q", "origin", "main"], self.owner, env={"KIT_FAKE_PUSHER": "owner"})
        self.write(self.owner, "kit.lock", self.lock_text())
        git(["commit", "-qam", "owner-override: add the standby host's key"], self.owner)
        git(["push", "-q", "origin", "HEAD:main"], self.owner, env={"KIT_FAKE_PUSHER": "owner"})

    def branch(self, name: str) -> None:
        git(["fetch", "-q", "upstream"], self.agent)
        git(["checkout", "-q", "-B", name, "upstream/main"], self.agent)

    def commit(self, files: Dict[str, str], message: str) -> None:
        for path, text in files.items():
            self.write(self.agent, path, text)
        git(["add", "-A"], self.agent)
        git(["commit", "-q", "-m", message], self.agent)

    def open_pr(self, summary: str, confirm_overview: bool = True, marks: Optional[List[str]] = None) -> int:
        if confirm_overview:
            changed = git(["diff", "--name-only", "upstream/main...HEAD"], self.agent).split()
            for area in ("app", "tests"):
                if any(p.startswith(area + "/") for p in changed):
                    self.kit_run(["overview", "confirm", area, "--no-change", "test change"], self.agent, "agent")
                    git(["add", "-A"], self.agent)
                    git(["commit", "-qm", "confirm overview"], self.agent)
        marks = marks if marks is not None else [DEFAULT_MARKS.get(h, "%s: applied" % h) for h, _ in preflight.HABITS
                                                 if not h.startswith("Peer review")]
        args = ["pr", "--summary", summary, "--session", "test:session-1"]
        for mark in marks:
            args += ["--mark", mark]
        out = self.kit_run(args, self.agent, "agent").stdout
        return int(out.split("PR #")[1].split()[0])

    def poll(self, host: Optional[str] = None, check: bool = True, **extra: str) -> dict:
        proc = self.kit_run(["runner", "poll", "--repo", "org/app"], self.dir, "kit-gatekeeper[bot]", host, check=check, **extra)
        lines = [l for l in proc.stdout.splitlines() if l.startswith("{")]
        return json.loads(lines[-1]) if lines else {"error": proc.stderr}

    def fake(self, actor: str):
        from kit.github import FakeGitHub
        return FakeGitHub(self.state, actor)

    def approve(self, number: int) -> None:
        gh = self.fake("owner")
        pr = gh.get_pr("org/app", number)
        gh.add_review("org/app", number, "APPROVED", pr["head_sha"])

    def main_tip(self) -> str:
        return git(["rev-parse", "main"], self.base)

    def cleanup(self) -> None:
        subprocess.run(["chmod", "-R", "u+w", self.dir], capture_output=True)
        shutil.rmtree(self.dir, ignore_errors=True)


class SandboxTest(unittest.TestCase):
    runner_user: Optional[str] = None
    extra_settings = ""
    extra_files: Dict[str, str] = {}

    def setUp(self) -> None:
        self.sb = Sandbox(runner_user=self.runner_user, extra_settings=self.extra_settings, extra_files=self.extra_files)

    def tearDown(self) -> None:
        if not os.environ.get("KIT_KEEP_SANDBOX"):
            self.sb.cleanup()
