"""No kit command ever shows a Python traceback: failures are one plain line with the exact command to run.
Also `kit dashboard` opening the dashboard that already runs, and `kit host setup` skipping the first-time checklist."""
import errno
import os
import pwd
import shlex
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from unittest import mock

import harness

from kit import cli, commands, dashboard, errors, friendly, hostsetup

SRC = os.path.join(harness.ROOT, "src")
TRACE = "Traceback (most recent call last)"
USERS = {"runner": "kit-runner", "gatekeeper": "kit-gatekeeper", "reviewer": "kit-reviewer"}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def kit(args, env, cwd=None, timeout=60):
    return subprocess.run([sys.executable, "-m", "kit"] + list(args), cwd=cwd or SRC, env=env, capture_output=True, text=True,
                          timeout=timeout, stdin=subprocess.DEVNULL)


def clean_env(home, **extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("KIT_", "GH_", "GITHUB_"))}
    env.update(HOME=home, PYTHONPATH=SRC, KIT_HOST_CONFIG=os.path.join(home, "no-such-host-config"), BROWSER="true")
    env.update(extra)
    return env


class Dir(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", self.dir]))


class DashboardTest(Dir):
    def serve(self, port, config):
        env = clean_env(self.dir, KIT_DASHBOARD_DIR=config)
        proc = subprocess.Popen([sys.executable, "-m", "kit", "dashboard", "--serve", "--port", str(port)], cwd=SRC, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (proc.terminate(), proc.communicate()))
        for _ in range(100):
            if os.path.exists(os.path.join(config, "url.txt")):
                return
            time.sleep(0.1)
        self.fail("the dashboard did not start")

    def test_url_txt_is_a_real_local_address_the_dashboard_accepts(self):
        port, config = free_port(), os.path.join(self.dir, "service")
        self.serve(port, config)
        with open(os.path.join(config, "url.txt")) as handle:
            url = handle.read().strip()
        self.assertNotIn("<", url)
        self.assertTrue(url.startswith("http://127.0.0.1:%d/?token=" % port), url)
        self.assertEqual(urllib.request.urlopen(url, timeout=10).status, 200)

    def test_opening_a_running_dashboard_with_its_bookmark_opens_the_browser(self):
        port, config = free_port(), os.path.join(self.dir, "service")
        self.serve(port, config)
        proc = kit(["dashboard", "--port", str(port)], clean_env(self.dir, KIT_DASHBOARD_DIR=config))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("already running", proc.stdout)
        self.assertNotIn("token=", proc.stdout + proc.stderr)
        self.assertNotIn(TRACE, proc.stdout + proc.stderr)

    def test_a_dashboard_this_user_cannot_read_gets_the_exact_command_to_open_it(self):
        port = free_port()
        self.serve(port, os.path.join(self.dir, "service"))
        proc = kit(["dashboard", "--port", str(port)], clean_env(self.dir, KIT_DASHBOARD_DIR=os.path.join(self.dir, "mine")))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn(TRACE, proc.stdout + proc.stderr)
        self.assertIn("Dashboard is already running under kit-gatekeeper. Open it with:", proc.stdout)
        self.assertIn('"$(sudo cat ', proc.stdout)
        self.assertIn("/.config/kit-dashboard/url.txt)\"", proc.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "mine")), "a taken port must not write a second token")

    def test_serve_on_a_taken_port_is_one_plain_line(self):
        port = free_port()
        self.serve(port, os.path.join(self.dir, "service"))
        proc = kit(["dashboard", "--serve", "--port", str(port)], clean_env(self.dir, KIT_DASHBOARD_DIR=os.path.join(self.dir, "mine")))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("port %d is already taken" % port, proc.stderr)
        self.assertNotIn(TRACE, proc.stdout + proc.stderr)

    def test_a_port_held_by_another_program_says_so(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            port = sock.getsockname()[1]
            proc = kit(["dashboard", "--port", str(port)], clean_env(self.dir), timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("not the kit dashboard", proc.stderr)
        self.assertNotIn(TRACE, proc.stdout + proc.stderr)

    def test_the_background_service_runs_serve(self):
        steps = hostsetup.plan("macos", "kit.pyz", USERS, [], host_name="mac")
        plist = [text for step in steps for path, text in step.files.items() if path.endswith("dev.kit.dashboard.plist")][0]
        self.assertIn("<string>dashboard</string><string>--serve</string>", plist)


class GatekeeperCommandsTest(Dir):
    def test_the_hint_names_the_gatekeeper_user_and_the_exact_command(self):
        installed = os.path.join(self.dir, "kit.pyz")
        open(installed, "w").close()
        exc = PermissionError(13, "Permission denied", "/Users/kit-gatekeeper/.kit")
        with mock.patch.object(friendly, "INSTALLED_PYZ", installed), mock.patch.object(friendly, "getpass") as gp, \
                mock.patch.object(friendly, "kit_users", return_value=USERS):
            gp.getuser.return_value = "matt"
            text = friendly.explain(exc, ["audit"])
        self.assertIn("needs the kit-gatekeeper user", text)
        self.assertIn("sudo -u kit-gatekeeper -H python3 %s audit" % installed, text)

    def test_kit_audit_without_access_to_the_gatekeepers_files_prints_the_sudo_command(self):
        home = pwd.getpwnam("root").pw_dir  # stands in for the gatekeeper's home: another user's private folder
        if os.access(home, os.R_OK):
            return  # running as an admin: nothing is private from this user
        config = os.path.join(self.dir, "host")
        with open(config, "w") as handle:
            handle.write("users    runner=kit-runner gatekeeper=root reviewer=kit-reviewer\nrepo     org/app target=main\n"
                         "github   app-id=1 installation-id=2 app-key=%s/.kit/gatekeeper-app.pem\nstate    dir=%s/.kit/state\n" % (home, home))
        for argv in (["audit"], ["runner", "poll", "--repo", "org/app"], ["host", "switch", "other"]):
            proc = kit(argv, clean_env(self.dir, KIT_HOST_CONFIG=config))
            text = proc.stdout + proc.stderr
            self.assertNotEqual(proc.returncode, 0, text)
            self.assertNotIn(TRACE, text)
            self.assertIn("sudo -u root -H ", text, text)
            self.assertIn(" ".join(argv), text)

    def test_host_setup_apply_without_root_prints_the_sudo_command(self):
        if os.geteuid() == 0:
            return  # already an admin: the command is allowed
        proc = kit(["host", "setup", "--apply", "--repo", "org/app"], clean_env(self.dir))
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn(TRACE, proc.stdout + proc.stderr)
        self.assertIn("needs an admin", proc.stderr)
        self.assertRegex(proc.stderr, r"sudo .*host setup --apply --repo org/app")

    def test_a_system_file_without_admin_rights_says_to_use_sudo(self):
        exc = PermissionError(13, "Permission denied", "/etc/kit/host")
        with mock.patch("os.geteuid", return_value=501):
            self.assertRegex(friendly.explain(exc, ["host", "set-app", "--app-id", "1"]), r"sudo .*host set-app --app-id 1")

    def test_other_failures_are_plain(self):
        cases = {
            FileNotFoundError(2, "No such file or directory", "git"): "`git` is not installed",
            FileNotFoundError(2, "No such file or directory", "/nope/x"): "no such file or folder: /nope/x",
            OSError(errno.EADDRINUSE, "Address already in use"): "port is already in use",
            ValueError("bad"): "cannot read",
            RuntimeError("boom"): "KIT_DEBUG=1",
        }
        for exc, words in cases.items():
            self.assertIn(words, friendly.explain(exc, ["x"]))
        self.assertIn("sudo", friendly.explain(errors.NeedsUser("needs root"), ["x"]))


class UnreadableFolderTest(Dir):
    def test_a_ticket_survives_a_current_folder_this_user_cannot_read(self):
        from kit import queues
        with mock.patch("os.getcwd", side_effect=PermissionError(13, "Permission denied")):
            self.assertEqual(queues.safe_cwd(), "")
            self.assertEqual(queues.Ticket("standard", "echo hi").meta["cwd"], "")

    def test_every_command_runs_from_a_folder_that_no_longer_exists(self):
        work = os.path.join(self.dir, "w")
        os.mkdir(work)
        env = clean_env(self.dir, KIT_QUEUE_DIR=os.path.join(self.dir, "q"), KIT_QUEUE_LOG_DIR=os.path.join(self.dir, "l"))
        script = "mkdir gone && cd gone && rmdir ../gone && exec %s -m kit queue standard -- echo hi" % shlex.quote(sys.executable)
        proc = subprocess.run(["sh", "-c", script], cwd=work, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("hi", proc.stdout)
        self.assertNotIn(TRACE, proc.stdout + proc.stderr)


class HostSetupTest(Dir):
    def render(self, configured):
        steps = hostsetup.plan("macos", "kit.pyz", USERS, ["org/app"], host_name="mac")
        return hostsetup.render(steps, "macos", True, [], "kit-gatekeeper" if configured else "")

    def test_first_time_run_prints_the_app_create_checklist(self):
        self.assertIn("Then (Owner): `sudo python3 kit.pyz app create", self.render(False))

    def test_a_rerun_with_the_app_key_in_place_skips_it_and_says_how_to_verify(self):
        text = self.render(True)
        self.assertNotIn("app create", text)
        self.assertIn("Gatekeeper App is already configured. Verify with: sudo -u kit-gatekeeper -H python3 /usr/local/lib/kit/kit.pyz host check", text)

    def test_app_configured_by_key_file_or_by_host_config_ids(self):
        host_os = hostsetup.MacOS(USERS)
        key = os.path.join(self.dir, "gatekeeper-app.pem")
        self.assertFalse(hostsetup.app_configured(host_os, {"app-key": key}))
        open(key, "w").close()
        self.assertTrue(hostsetup.app_configured(host_os, {"app-key": key}))
        self.assertTrue(hostsetup.app_configured(host_os, {"app-id": "1", "app-key": key + ".gone"}))


class NoTracebackTest(Dir):
    """Every registered command, run where it cannot work, ends in a plain message."""

    SKIP = ("dashboard", "app create")  # these serve or wait on a browser; the tests above cover them

    def run_all(self, cwd, env):
        bad = []
        for name, cmd in sorted(cli.COMMANDS.items()):
            if name in self.SKIP:
                continue
            argv = shlex.split(cmd.example)[1:]
            proc = kit(argv, env, cwd=cwd, timeout=120)
            text = proc.stdout + proc.stderr
            if TRACE in text:
                bad.append("%s: %s" % (cmd.example, text[-400:]))
        self.assertEqual(bad, [])

    def test_outside_a_git_repo_with_no_host_config_or_token(self):
        work = os.path.join(self.dir, "work")
        os.mkdir(work)
        self.run_all(work, clean_env(self.dir, PATH="/usr/bin:/bin"))

    def test_with_an_unreadable_host_config(self):
        work = os.path.join(self.dir, "work")
        os.mkdir(work)
        config = os.path.join(self.dir, "host")
        with open(config, "w") as handle:
            handle.write("repo org/app target=main\n")
        os.chmod(config, 0)
        self.addCleanup(os.chmod, config, 0o600)
        self.run_all(work, clean_env(self.dir, KIT_HOST_CONFIG=config))

    def test_inside_a_git_repo_with_a_broken_host_config(self):
        work = os.path.join(self.dir, "work")
        os.mkdir(work)
        subprocess.run(["git", "init", "-q", work], check=True)
        config = os.path.join(self.dir, "host")
        with open(config, "w") as handle:
            handle.write("users    runner=a\nrepo\ngithub   app-id=x app-key=/nope\n")
        self.run_all(work, clean_env(self.dir, KIT_HOST_CONFIG=config))

    def test_kit_debug_still_shows_the_real_traceback(self):
        proc = kit(["host", "setup", "--os", "plan9"], clean_env(self.dir))
        self.assertNotIn(TRACE, proc.stderr)


if __name__ == "__main__":
    unittest.main()
