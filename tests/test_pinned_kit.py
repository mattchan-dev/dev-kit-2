"""Runner hosts use a new kit release on their own: every scheduled job and the dashboard service hand over to the kit
main pins in kit.lock (checksum-checked, as the poll does), so a host needs no install when the pin moves, up or down.
The root-owned launcher is never replaced by a job; `kit host check` warns when it is not the pinned kit."""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import unittest
import urllib.request
from unittest import mock

from harness import Sandbox, SandboxTest, git, pyz

from kit import host as hostmod, runner

JOBS = (["runner", "nightly"], ["runner", "release-run"], ["runner", "maintenance"], ["runner", "sweep"], ["audit"])


def pin(sb: Sandbox, version: str, lock_version: str = "") -> None:
    """The Owner points main at another kit: kit.pyz from `version`, kit.lock naming lock_version's checksum."""
    git(["pull", "-q", "origin", "main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
    shutil.copy(pyz(version), os.path.join(sb.owner, "kit.pyz"))
    sb.write(sb.owner, "kit.lock", sb.lock_text(lock_version or version, pyz(lock_version or version)))
    git(["add", "kit.pyz", "kit.lock"], sb.owner)
    git(["commit", "-qm", "owner-override: pin %s" % version], sb.owner)
    git(["push", "-q", "origin", "HEAD:main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})


def job(sb: Sandbox, args, kit=None, check=True) -> subprocess.CompletedProcess:
    return sb.kit_run(args + ["--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]", check=check, kit=kit)


class ArgvTest(unittest.TestCase):
    def test_one_repo_replaces_all_and_any_repo(self):
        for argv, want in ((["kit", "runner", "nightly", "--all"], ["runner", "nightly", "--repo", "a/b"]),
                           (["kit", "runner", "maintenance", "--repo", "x/y", "--now"], ["runner", "maintenance", "--now", "--repo", "a/b"]),
                           (["kit", "runner", "sweep", "--repo=x/y"], ["runner", "sweep", "--repo", "a/b"])):
            with mock.patch.object(sys, "argv", argv):
                self.assertEqual(runner.argv_for("a/b"), want)


class InstallCommandTest(unittest.TestCase):
    LOCK = {"version": "release-5", "checksum": "sha256:" + "ab" * 32}

    def test_a_github_release_source_downloads_checks_and_installs(self):
        line = runner.install_command(dict(self.LOCK, source="https://github.com/org/kit/releases/download"), "/usr/local/lib/kit/kit.pyz")
        self.assertEqual(line, "gh release download release-5 -R org/kit -p kit.pyz -D /tmp/kit-release-5 --clobber && "
                               "echo '%s  /tmp/kit-release-5/kit.pyz' | shasum -a 256 -c && "
                               "sudo install -m 755 /tmp/kit-release-5/kit.pyz /usr/local/lib/kit/kit.pyz" % ("ab" * 32))

    def test_other_sources_curl_or_copy(self):
        self.assertIn("curl -fsSL https://x.example/rel/release-5/kit.pyz -o /tmp/kit-release-5/kit.pyz",
                      runner.install_command(dict(self.LOCK, source="https://x.example/rel/"), "/k.pyz"))
        self.assertIn("cp /srv/rel/release-5/kit.pyz /tmp/kit-release-5/", runner.install_command(dict(self.LOCK, source="/srv/rel"), "/k.pyz"))


class PinnedKitJobsTest(SandboxTest):
    def test_every_job_runs_with_a_newly_pinned_kit_without_an_install(self):
        sb = self.sb
        pin(sb, "release-2")
        for args in JOBS:
            out = job(sb, args).stdout
            self.assertIn("org/app: kit release-1 hands over to release-2, the kit main pins", out, args)
            self.assertIn("kit release-2", out.split("hands over", 1)[1], args)
            self.assertNotIn("kit release-1:", out, args)

    def test_a_downgrade_is_followed_the_same_way(self):
        sb = self.sb
        out = job(sb, ["runner", "maintenance"], kit=pyz("release-2")).stdout
        self.assertIn("org/app: kit release-2 hands over to release-1, the kit main pins", out)
        self.assertIn("org/app: kit release-1\n", out)

    def test_the_pinned_kit_runs_its_job_itself(self):
        out = job(self.sb, ["runner", "sweep"]).stdout
        self.assertNotIn("hands over", out)
        self.assertIn("org/app: kit release-1: ", out)

    def test_a_kit_pyz_that_fails_its_checksum_makes_every_job_refuse(self):
        sb = self.sb
        pin(sb, "release-2", lock_version="release-1")
        for args in JOBS:
            proc = job(sb, args, check=False)
            self.assertNotEqual(proc.returncode, 0, args)
            self.assertIn("does not match the checksum in kit.lock; refusing to run it", proc.stdout + proc.stderr, args)
            self.assertNotIn("kit release-2", proc.stdout, args)


class LauncherCheckTest(SandboxTest):
    def test_host_check_warns_when_the_launcher_is_not_the_pinned_kit(self):
        sb = self.sb
        with mock.patch.dict(os.environ, {"KIT_HOST_CONFIG": sb.hosts["wsl-a"]}):
            host = hostmod.load()
            self.assertEqual(runner.launcher_warnings(host, pyz("release-2")), [], "no state clone yet: nothing to compare")
            sb.poll()
            warning = runner.launcher_warnings(host, pyz("release-2"))
            self.assertEqual(len(warning), 1)
            self.assertIn("is not release-1, the kit main pins. Jobs and the dashboard hand over", warning[0])
            self.assertIn("sudo install -m 755 /tmp/kit-release-1/kit.pyz %s" % pyz("release-2"), warning[0])
            self.assertEqual(runner.launcher_warnings(host, pyz("release-1")), [])
            self.assertEqual(runner.launcher_warnings(host, os.path.join(sb.dir, "missing.pyz")), [])
            pin(sb, "release-2", lock_version="release-1")
            sb.poll(check=False)
            self.assertIn("refusing to run it", runner.launcher_warnings(host, pyz("release-1"))[0])


class PinnedDashboardTest(SandboxTest):
    def serve(self, port: int) -> subprocess.Popen:
        env = self.sb.env("kit-gatekeeper[bot]", KIT_DASHBOARD_DIR=os.path.join(self.sb.dir, "dash"), KIT_PIN_CHECK_SECONDS="1")
        proc = subprocess.Popen([sys.executable, self.sb.kit, "dashboard", "--serve", "--port", str(port)], cwd=self.sb.dir,
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: proc.poll() is None and (proc.terminate(), proc.communicate()))
        return proc

    def version(self, port: int) -> str:
        url_file = os.path.join(self.sb.dir, "dash", "url.txt")
        for _ in range(100):
            try:
                with open(url_file) as handle:
                    token = handle.read().strip().split("token=")[1]
                url = "http://127.0.0.1:%d/status.json?token=%s" % (port, token)
                return json.loads(urllib.request.urlopen(url, timeout=5).read())["kit_version"]
            except (OSError, IndexError, ValueError):
                time.sleep(0.1)
        self.fail("the dashboard never answered")

    def test_the_dashboard_service_moves_to_a_new_pin_on_its_own(self):
        sb = self.sb
        sb.poll()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        first = self.serve(port)
        self.assertEqual(self.version(port), "release-1")
        pin(sb, "release-2")
        sb.poll()
        _, err = first.communicate(timeout=30)
        self.assertIn("main now pins release-2; stopping so the service restarts in it", err)
        os.remove(os.path.join(sb.dir, "dash", "url.txt"))
        second = self.serve(port)
        self.assertEqual(self.version(port), "release-2", "the launcher (release-1) handed the restarted service to release-2")
        second.terminate()
        _, err = second.communicate(timeout=30)
        self.assertIn("dashboard: kit release-1 hands over to release-2, the kit main pins", err)


if __name__ == "__main__":
    unittest.main()
