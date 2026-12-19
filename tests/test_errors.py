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
    env = harness.outer_env(("KIT_", "GH_", "GITHUB_"))
    env.update(HOME=home, PYTHONPATH=os.pathsep.join([SRC] + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]), KIT_HOST_CONFIG=os.path.join(home, "no-such-host-config"), KIT_QUEUE_DIR=os.path.join(home, "queues"), BROWSER="true")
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
        with open(os.path.join(config, "url.txt")) as handle:
            self.assertEqual(proc.stdout.splitlines()[-1], "  " + handle.read().strip(), "the address is printed on its own line")
        self.assertNotIn(TRACE, proc.stdout + proc.stderr)

    def test_a_dashboard_this_user_cannot_read_gets_the_exact_command_to_open_it(self):
        port = free_port()
        self.serve(port, os.path.join(self.dir, "service"))
        bin_dir = os.path.join(self.dir, "bin")
        os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, "sudo"), "w") as handle:
            handle.write("#!/bin/sh\necho \"$@\" > \"%s\"\necho 'sudo: a password is required' >&2\nexit 1\n" % os.path.join(self.dir, "sudo-args"))
        os.chmod(os.path.join(bin_dir, "sudo"), 0o755)
        env = clean_env(self.dir, KIT_DASHBOARD_DIR=os.path.join(self.dir, "mine"))
        env["PATH"] = bin_dir + os.pathsep + env.get("PATH", os.defpath)
        proc = kit(["dashboard", "--port", str(port)], env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn(TRACE, proc.stdout + proc.stderr)
        with open(os.path.join(self.dir, "sudo-args")) as handle:
            self.assertRegex(handle.read(), r"^-u kit-gatekeeper cat .*/\.config/kit-dashboard/url\.txt$", "sudo was tried first")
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
        home = os.path.join(self.dir, "srv", "gatekeeper")
        exc = PermissionError(13, "Permission denied", os.path.join(home, ".kit"))
        with mock.patch.object(friendly, "INSTALLED_PYZ", installed), mock.patch.object(friendly, "getpass") as gp, \
                mock.patch.object(friendly, "kit_users", return_value=USERS), \
                mock.patch.dict(os.environ, harness.fake_os_users(self.dir, {"kit-gatekeeper": home})):
            gp.getuser.return_value = "alice"
            text = friendly.explain(exc, ["audit"])
        self.assertIn("needs the kit-gatekeeper user", text)
        self.assertIn("sudo -u kit-gatekeeper -H python3 %s audit" % installed, text)

    def test_kit_audit_without_access_to_the_gatekeepers_files_prints_the_sudo_command(self):
        home = pwd.getpwnam("root").pw_dir  # stands in for the gatekeeper's home: another user's private folder
        if os.access(home, os.R_OK):
            self.skipTest("this user can read root's home, so no real folder is private to test against")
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
        proc = kit(["host", "setup", "--apply", "--repo", "org/app"], clean_env(self.dir, **harness.fake_os_users(self.dir)))
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn(TRACE, proc.stdout + proc.stderr)
        self.assertIn("needs an admin", proc.stderr)
        self.assertRegex(proc.stderr, r"sudo .*host setup --apply --repo org/app")

    def test_a_system_file_without_admin_rights_says_to_use_sudo(self):
        exc = PermissionError(13, "Permission denied", "/etc/kit/host")
        with mock.patch.dict(os.environ, harness.fake_os_users(self.dir, admin=False)):
            self.assertRegex(friendly.explain(exc, ["host", "set-app", "--app-id", "1"]), r"sudo .*host set-app --app-id 1")

    def test_other_failures_are_plain(self):
        cases = {
            FileNotFoundError(2, "No such file or directory", "git"): "`git` is not installed",
            FileNotFoundError(2, "No such file or directory", "/nope/x"): "no such file or folder: /nope/x",
            OSError(errno.EADDRINUSE, "Address already in use"): "port is already in use",
            ValueError("bad"): "internal error in kit (ValueError: bad). This is a kit bug",
            KeyError("k"): "KIT_DEBUG=1",
            RuntimeError("boom"): "KIT_DEBUG=1",
        }
        for exc, words in cases.items():
            self.assertIn(words, friendly.explain(exc, ["x"]))
        self.assertIn("sudo", friendly.explain(errors.NeedsUser("needs root"), ["x"]))


class ErrorLayerTest(Dir):
    """Unattended runs (launchd, systemd) keep the real trace of a kit bug; every message is scrubbed."""
    TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3"

    class Pipe:  # stderr of a launchd job: not a terminal
        def __init__(self, tty=False):
            self.text, self.tty = "", tty

        def write(self, text):
            self.text += text

        def flush(self):
            pass

        def isatty(self):
            return self.tty

    def report(self, exc, tty=False):
        stream = self.Pipe(tty)
        with mock.patch.object(friendly, "log_dirs", return_value=[os.path.join(self.dir, "state")]):
            try:
                raise exc
            except Exception as caught:
                code = friendly.report(caught, "runner poll", ["runner", "poll"], stream)
        return code, stream.text, os.path.join(self.dir, "state", "last-error.log")

    def test_every_message_is_scrubbed(self):
        for exc in (errors.KitError("push failed with " + self.TOKEN), RuntimeError("token " + self.TOKEN),
                    OSError(5, "I/O error " + self.TOKEN)):
            text = friendly.explain(exc, ["x"])
            self.assertNotIn(self.TOKEN, text, exc)

    def test_a_kit_bug_off_a_terminal_prints_the_scrubbed_trace_and_writes_last_error_log(self):
        code, text, log = self.report(KeyError("missing " + self.TOKEN))
        self.assertEqual(code, 1)
        self.assertIn("internal error in kit (KeyError", text)
        self.assertIn(TRACE, text)
        self.assertIn("Full trace: " + log, text)
        self.assertNotIn(self.TOKEN, text)
        with open(log) as handle:
            logged = handle.read()
        self.assertIn(TRACE, logged)
        self.assertIn("kit runner poll", logged)
        self.assertNotIn(self.TOKEN, logged)
        self.assertEqual(os.stat(log).st_mode & 0o777, 0o600)

    def test_on_a_terminal_the_bug_is_one_message_and_the_log(self):
        _, text, log = self.report(KeyError("k"), tty=True)
        self.assertNotIn(TRACE, text)
        self.assertTrue(os.path.exists(log))

    def test_an_environment_problem_stays_plain_but_is_logged(self):
        _, text, log = self.report(FileNotFoundError(2, "No such file or directory", "/nope/x"))
        self.assertNotIn(TRACE, text)
        self.assertIn("no such file or folder: /nope/x", text)
        self.assertTrue(os.path.exists(log))

    def test_a_kit_error_writes_no_log(self):
        _, text, log = self.report(errors.KitError("PR #3 waits for the Owner"))
        self.assertEqual(text, "kit runner poll: PR #3 waits for the Owner\n")
        self.assertFalse(os.path.exists(log))

    def test_the_log_falls_back_when_the_state_folder_is_not_writable(self):
        locked = os.path.join(self.dir, "locked")
        os.mkdir(locked, 0o500)
        self.addCleanup(os.chmod, locked, 0o700)
        if os.access(locked, os.W_OK):
            return  # running as root: nothing is read-only
        path = friendly.write_error_log("trace", [os.path.join(locked, "state"), os.path.join(self.dir, "home")])
        self.assertEqual(path, os.path.join(self.dir, "home", "last-error.log"))
        self.assertEqual(friendly.write_error_log("trace", [os.path.join(locked, "state")]), "")

    def test_cli_main_reports_bugs_and_exits_quietly_on_a_broken_pipe(self):
        def boom(_args):
            raise ValueError("bad")

        def pipe(_args):
            raise BrokenPipeError()

        stream = self.Pipe()
        with mock.patch.dict(cli.COMMANDS, {"zz-bug": cli.Command("zz-bug", "s", "kit zz-bug", [], boom, False),
                                            "zz-pipe": cli.Command("zz-pipe", "s", "kit zz-pipe", [], pipe, False)}), \
                mock.patch.object(friendly, "log_dirs", return_value=[self.dir]), mock.patch.object(cli, "quiet_stdout"), \
                mock.patch.dict(os.environ, {"KIT_DEBUG": ""}), mock.patch("sys.stderr", stream):
            self.assertEqual(cli.main(["zz-bug"]), 1)
            self.assertEqual(cli.main(["zz-pipe"]), 0)
        self.assertIn("internal error in kit (ValueError: bad)", stream.text)
        self.assertIn(TRACE, stream.text)
        self.assertNotIn("Check the file or setting you passed", stream.text)

    def test_the_retry_hint_names_only_the_gatekeeper_never_a_sandbox_user(self):
        with mock.patch.object(friendly, "kit_users", return_value=USERS), mock.patch.object(friendly, "getpass") as gp, \
                mock.patch.object(friendly, "homes_of", side_effect=lambda user: ["/home/" + user]):
            gp.getuser.return_value = "alice"
            self.assertEqual(friendly.kit_user_owning("/home/kit-gatekeeper/.kit/state"), "kit-gatekeeper")
            self.assertIsNone(friendly.kit_user_owning("/home/kit-runner/work"))
            self.assertIsNone(friendly.kit_user_owning("/home/kit-reviewer/x"))
            text = friendly.explain(PermissionError(13, "Permission denied", "/home/kit-runner/work"), ["audit"])
        self.assertNotIn("sudo -u kit-runner", text)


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
        # A stand-in `xcrun`: the real one waits on CoreSimulatorService, which never answers for a user with no GUI session.
        stubs = os.path.join(self.dir, "stub-bin")
        os.makedirs(stubs, exist_ok=True)
        with open(os.path.join(stubs, "xcrun"), "w") as handle:
            handle.write("#!/bin/sh\necho 'xcrun: stub for tests' >&2\nexit 1\n")
        os.chmod(os.path.join(stubs, "xcrun"), 0o755)
        env = dict(env, PATH=stubs + os.pathsep + env.get("PATH", os.defpath))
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
