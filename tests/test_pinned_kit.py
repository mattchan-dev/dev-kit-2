"""Runner hosts use a new kit release on their own: the scheduled jobs (but the sweep and the audit, which stay on the
installed launcher) and the dashboard service hand over to the kit main pins in kit.lock (checksum-checked, as the poll
does), so a host needs no install when the pin moves, up or down. The root-owned launcher is never replaced by a job;
`kit host check` warns when it is not the pinned kit."""
import argparse
import atexit
import io
import json
import os
import random
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import zipfile
from typing import Dict
from unittest import mock

from harness import Sandbox, SandboxTest, git, pyz

from kit import errors, host as hostmod, hostsetup, launcher, lockfile, runner

JOBS = [[a for a in args if a != "--all"] for name, args, schedule in hostsetup.JOBS
        if schedule != "always" and name not in ("poll", "sweep", "audit")]
JOBS.append(["runner", "release-run"])
_OLDER: Dict[str, str] = {}


def kit_without_the_certified_pin_rule() -> str:
    """A runnable kit.pyz built afresh from this checkout's source with the follows-only-certified-pins capability taken
    out, as every kit from before that rule is; it needs no git history, so it builds on a shallow clone."""
    if "pyz" not in _OLDER:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        folder = tempfile.mkdtemp()
        atexit.register(shutil.rmtree, folder, True)
        for part in ("src", "scripts"):
            shutil.copytree(os.path.join(root, part), os.path.join(folder, part), ignore=shutil.ignore_patterns("__pycache__"))
        init = os.path.join(folder, "src", "kit", "__init__.py")
        with open(init) as handle:
            text = handle.read()
        marker = 'CAPABILITIES = ("follows-only-certified-pins", "runner merge-ready")'
        if marker not in text:
            raise AssertionError("src/kit/__init__.py no longer declares %s" % marker)
        with open(init, "w") as handle:
            handle.write(text.replace(marker, "CAPABILITIES = ()"))
        out = os.path.join(folder, "kit.pyz")
        subprocess.run([sys.executable, os.path.join(folder, "scripts", "build_pyz.py"), "--version", "release-5", "--out", out],
                       check=True, capture_output=True)
        _OLDER["pyz"] = out
    return _OLDER["pyz"]


def pin(sb: Sandbox, version: str, lock_version: str = "", kit_path: str = "", source: str = "") -> None:
    """The Owner points main at another kit: kit.pyz from `version` (or kit_path), kit.lock naming lock_version's checksum
    (and source, the release folder or URL, when given)."""
    git(["pull", "-q", "origin", "main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
    shutil.copy(kit_path or pyz(version), os.path.join(sb.owner, "kit.pyz"))
    lock = sb.lock_text(lock_version or version, kit_path or pyz(lock_version or version))
    sb.write(sb.owner, "kit.lock", lock + ("source=%s\n" % source if source else ""))
    git(["add", "kit.pyz", "kit.lock"], sb.owner)
    git(["commit", "-qm", "owner-override: pin %s" % version], sb.owner)
    git(["push", "-q", "origin", "HEAD:main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})


def kit_archive(payload: bytes) -> bytes:
    """A kit.pyz stand-in that declares the certified-pin rule, so a host would hand over to it."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("kit/__init__.py", 'CAPABILITIES = ("follows-only-certified-pins",)\n')
        archive.writestr("payload", payload)
    return buffer.getvalue()


def job(sb: Sandbox, args, kit=None, check=True) -> subprocess.CompletedProcess:
    return sb.kit_run(args + ["--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]", check=check, kit=kit)


class ArgvTest(unittest.TestCase):
    def test_every_command_line_parses_back_to_the_same_args(self):
        from kit import cli, commands
        for name, cmd in cli.COMMANDS.items():
            args = cmd.parser().parse_args(shlex.split(cmd.example)[1 + len(name.split()):])
            rebuilt = cli.argv_of(name, args)
            self.assertEqual(rebuilt[:len(name.split())], name.split())
            self.assertEqual(vars(cmd.parser().parse_args(rebuilt[len(name.split()):])), vars(args), (name, rebuilt))
        self.assertGreater(len(cli.COMMANDS), 30)

    def test_every_kind_of_option_survives(self):
        from kit import cli
        options = [cli.opt("-p", "--port", type=int, default=8000), cli.opt("--no-color", dest="color", action="store_false"),
                   cli.opt("-v", "--verbose", action="count", default=0), cli.opt("--mode", action="store_const", const="fast"),
                   cli.opt("--tag", action="append"), cli.opt("--summary"), cli.opt("files", nargs="*")]
        with mock.patch.dict(cli.COMMANDS, {"probe": cli.Command("probe", "s", "kit probe", options, None, False)}):
            parser = cli.COMMANDS["probe"].parser()
            for argv in (["-p", "9", "--no-color", "-vvv", "--mode", "--tag=-a", "--tag", "b c", "--summary=-x", "--", "-f", "g"], []):
                args = parser.parse_args(argv)
                rebuilt = cli.argv_of("probe", args)
                self.assertEqual(vars(parser.parse_args(rebuilt[1:])), vars(args), rebuilt)

    def test_generated_arguments_of_every_kind_parse_back_the_same_or_fail_loudly(self):
        from kit import cli
        options = [cli.opt("-p", "--port", type=int, default=8000), cli.opt("--no-color", dest="color", action="store_false"),
                   cli.opt("-v", "--verbose", action="count", default=0), cli.opt("--mode", action="store_const", const="fast"),
                   cli.opt("--tag", action="append"), cli.opt("--summary"), cli.opt("--pair", nargs=2), cli.opt("files", nargs="*")]
        pieces = ["a", "-x", "--y", "=", "a b", "", "-", "--", "x=y", "-1", "--port=1", " "]
        rand = random.Random(3)

        def text():
            return "".join(rand.choice(pieces) for _ in range(rand.randint(1, 3)))

        with mock.patch.dict(cli.COMMANDS, {"probe": cli.Command("probe", "s", "kit probe", options, None, False)}):
            parser = cli.COMMANDS["probe"].parser()
            refused = 0
            for _ in range(300):
                args = parser.parse_args([])
                args.port = rand.choice([8000, rand.randint(-5, 70000)])
                args.color = rand.random() < 0.5
                args.verbose = rand.randint(0, 3)
                args.mode = rand.choice([None, "fast"])
                args.tag = rand.choice([None, [text() for _ in range(rand.randint(1, 3))]])
                args.summary = rand.choice([None, text()])
                args.pair = rand.choice([None, [text(), text()]])
                args.files = [text() for _ in range(rand.randint(0, 3))]
                try:
                    rebuilt = cli.argv_of("probe", args)
                except errors.KitError:
                    refused += 1
                    self.assertTrue(any(v.startswith("-") for v in args.pair or []) or "--" in (args.tag or []) + [args.summary], vars(args))
                    continue
                self.assertEqual(vars(parser.parse_args(rebuilt[1:])), vars(args), rebuilt)
            self.assertLess(refused, 200)

    def test_a_dash_value_that_cannot_be_passed_on_fails_loudly(self):
        from kit import cli
        with mock.patch.dict(cli.COMMANDS, {"probe": cli.Command("probe", "s", "kit probe", [cli.opt("--pair", nargs=2)], None, False)}):
            parser = cli.COMMANDS["probe"].parser()
            ok = parser.parse_args(["--pair", "a", "b"])
            self.assertEqual(vars(parser.parse_args(cli.argv_of("probe", ok)[1:])), vars(ok))
            with self.assertRaises(errors.KitError):
                cli.argv_of("probe", argparse.Namespace(pair=["-a", "b"]))

    def test_options_with_values_flags_and_repeats_survive(self):
        from kit import cli, commands
        for name, argv in (("runner maintenance", ["--bot", "refresh data", "--now", "--all"]), ("audit", ["--json", "/tmp/r.json", "--repo", "a/b"]),
                           ("dashboard", ["--serve", "--port", "9000", "--bind", "0.0.0.0"]), ("pr", ["--summary", "x", "--mark", "A: applied", "--mark", "B: skipped (y)"])):
            parser = cli.COMMANDS[name].parser()
            args = parser.parse_args(argv)
            self.assertEqual(vars(parser.parse_args(cli.argv_of(name, args)[len(name.split()):])), vars(args), name)
        args = cli.COMMANDS["runner nightly"].parser().parse_args(["--all"])
        self.assertEqual(cli.argv_of("runner nightly", args, drop=("repo", "all")), ["runner", "nightly"])

    def test_the_command_comes_from_the_job_not_the_process(self):
        from kit import autocmd
        seen = []
        with mock.patch.object(sys, "argv", ["something", "else", "--all"]), mock.patch.object(autocmd.hostmod, "load"), \
                mock.patch.object(autocmd.github, "for_role"), mock.patch("kit.commands.host_repos", return_value=["a/b"]), \
                mock.patch.object(autocmd.runner, "Workspace", side_effect=lambda repo, gh, host: mock.Mock(repo=repo)), \
                mock.patch.object(autocmd.runner, "run_pinned", side_effect=lambda ws, argv: seen.append(argv) or 0):
            autocmd.cmd_maintenance(mock.Mock(bot="refresh", now=True, repo="a/b", all=False))
        self.assertEqual(seen, [["runner", "maintenance", "--bot=refresh", "--now", "--repo", "a/b"]])


class InstallCommandTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.work, True)
        self.release = os.path.join(self.work, "releases", "release-5")
        os.makedirs(self.release)
        with open(os.path.join(self.release, "kit.pyz"), "wb") as handle:
            handle.write(b"pinned kit")
        self.lock = {"version": "release-5", "source": os.path.join(self.work, "releases"), "checksum": lockfile.checksum(b"pinned kit")}
        self.target = os.path.join(self.work, "launcher dir", "kit.pyz")
        os.makedirs(os.path.dirname(self.target))
        self.fake_bin = os.path.join(self.work, "bin")
        self.options_seen = os.path.join(self.work, "options-seen")
        os.makedirs(self.fake_bin)
        for tool in ("gh", "curl"):
            with open(os.path.join(self.fake_bin, tool), "w") as handle:
                handle.write("#!/bin/sh\nfor a in \"$@\"; do printf '%%s\\n' \"$a\"; done >> %s\nexit 1\n" % shlex.quote(self.options_seen))
            os.chmod(os.path.join(self.fake_bin, tool), 0o755)

    def run_line(self, lock):
        line = launcher.install_command(lock, self.target)
        if not line:
            return None
        self.assertIn("sudo install -m 755 \"$d/kit.pyz\" ", line)
        return subprocess.run(["bash", "-c", line.replace("sudo ", "")], capture_output=True, text=True,
                              env=dict(os.environ, PATH=self.fake_bin + os.pathsep + os.environ["PATH"]))

    def test_it_downloads_into_a_fresh_private_folder_checks_installs_and_checks_again(self):
        proc = self.run_line(self.lock)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(self.target, "rb") as handle:
            self.assertEqual(handle.read(), b"pinned kit")
        self.assertIn("d=$(mktemp -d)", launcher.install_command(self.lock, self.target))

    def test_a_copy_that_fails_its_check_after_install_never_replaces_the_launcher(self):
        with open(self.target, "wb") as handle:
            handle.write(b"old launcher")
        line = launcher.install_command(self.lock, self.target).replace("sudo install -m 755", "sudo sh -c 'echo corrupt > \"$2\"' -")
        proc = subprocess.run(["bash", "-c", line.replace("sudo ", "")], capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0)
        with open(self.target, "rb") as handle:
            self.assertEqual(handle.read(), b"old launcher")

    def test_a_wrong_checksum_installs_nothing(self):
        proc = self.run_line(dict(self.lock, checksum=lockfile.checksum(b"another kit")))
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(os.path.exists(self.target))

    def test_values_from_kit_lock_stay_words(self):
        marker = os.path.join(self.work, "pwned")
        self.assertEqual(launcher.install_command(dict(self.lock, version="release-5; touch %s" % marker), self.target), "")
        self.run_line(dict(self.lock, source=self.lock["source"] + "; touch %s" % marker))
        self.assertFalse(os.path.exists(marker))

    def test_a_version_or_checksum_that_is_not_plain_gets_no_install_line(self):
        for bad in ({"version": "--output=/home/admin/.bashrc"}, {"version": "-O"}, {"version": ""}, {"version": "../x"},
                    {"checksum": "sha256:--help"}, {"checksum": "sha256:" + "A" * 64},
                    {"version": "release-5\n"}, {"checksum": "sha256:" + "a" * 64 + "\n"}):
            for source in (self.lock["source"], "https://x.example/rel", "https://github.com/org/kit/releases/download"):
                self.assertEqual(launcher.install_command(dict(self.lock, source=source, **bad), self.target), "", (bad, source))

    def test_a_source_that_starts_with_a_dash_is_an_operand_not_an_option(self):
        folder = os.path.join(self.work, "-r")
        os.makedirs(os.path.join(folder, "release-5"))
        shutil.copy(os.path.join(self.release, "kit.pyz"), os.path.join(folder, "release-5", "kit.pyz"))
        line = launcher.install_command(dict(self.lock, source="-r"), self.target)
        self.assertIn("cp -- -r/release-5/kit.pyz", line)
        proc = subprocess.run(["bash", "-c", line.replace("sudo ", "")], capture_output=True, text=True, cwd=self.work)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_generated_kit_lock_values_never_run_as_shell(self):
        rand = random.Random(38)
        marker = os.path.join(self.work, "pwned")
        pieces = ["$(touch %s)" % marker, "`touch %s`" % marker, "; touch %s" % marker, "' ; touch %s ; '" % marker,
                  '" ; touch %s ; "' % marker, "&& touch %s" % marker, "| touch %s" % marker, "\n touch %s\n" % marker, "$d", "*", "~",
                  "--output=%s" % marker, "-O", "-o%s" % marker, "--", "-"]
        for _ in range(60):
            lock = dict(self.lock)
            for key in rand.sample(["version", "source"], rand.randint(1, 2)):
                lock[key] = "".join(rand.choice(pieces + ["release-5", "x", "/", " "]) for _ in range(rand.randint(1, 4)))
            for source in (lock.get("source", ""), "https://x.example/" + lock.get("source", ""), "https://github.com/a/b/releases/download"):
                self.run_line(dict(lock, source=source))
                self.assertFalse(os.path.exists(marker), lock)
        with open(self.options_seen) as handle:
            arguments = handle.read().splitlines()
        self.assertTrue(any(marker in a for a in arguments), "the generated values reached gh and curl")
        self.assertFalse([a for a in arguments if marker in a and a.startswith("-")], "a kit.lock value became an option of gh or curl")

    def test_a_github_release_or_url_source(self):
        self.assertIn("curl -fsSL -o \"$d/kit.pyz\" https://github.com/org/kit/releases/download/release-5/kit.pyz",
                      launcher.install_command(dict(self.lock, source="https://github.com/org/kit/releases/download"), "/k.pyz"))
        self.assertIn("curl -fsSL -o \"$d/kit.pyz\" https://x.example/rel/release-5/kit.pyz",
                      launcher.install_command(dict(self.lock, source="https://x.example/rel/"), "/k.pyz"))


class EachRepoTest(unittest.TestCase):
    def test_some_repos_hand_over_some_fail_and_the_rest_still_run(self):
        from kit import autocmd, commands, friendly
        outcomes = {"org/a": 0, "org/b": 1, "org/c": errors.KitError("kit.pyz on org/c main does not match"), "org/d": None}
        done = []

        def pinned(ws, argv):
            if isinstance(outcomes[ws.repo], Exception):
                raise outcomes[ws.repo]
            return outcomes[ws.repo]

        with mock.patch.object(autocmd.hostmod, "load"), mock.patch.object(autocmd.github, "for_role"), \
                mock.patch.object(commands, "host_repos", return_value=list(outcomes)), \
                mock.patch.object(autocmd.runner, "Workspace", side_effect=lambda repo, gh, host: mock.Mock(repo=repo)), \
                mock.patch.object(autocmd.runner, "run_pinned", side_effect=pinned), \
                mock.patch.object(friendly, "report", return_value=1) as reported, mock.patch("sys.stdout") as out:
            code = autocmd.each_repo(mock.Mock(), lambda ws, settings, user: done.append(ws.repo), "runner nightly")
        self.assertEqual((code, done), (1, ["org/d"]))
        self.assertIn("org/d: kit ", "".join(c.args[0] for c in out.write.call_args_list))
        self.assertEqual(reported.call_count, 1)


class SweepStandbyTest(unittest.TestCase):
    def test_a_standby_host_skips_the_sweep_before_reading_settings_that_may_not_parse(self):
        from kit import autocmd, commands, friendly
        ws = mock.Mock(repo="org/app")
        ws.host.name.return_value = "wsl-b"
        ws.settings_at.side_effect = errors.KitError("kit-settings on main does not parse")
        with mock.patch.object(autocmd.hostmod, "load"), mock.patch.object(autocmd.github, "for_role"), \
                mock.patch.object(commands, "host_repos", return_value=["org/app"]), \
                mock.patch.object(autocmd.runner, "Workspace", return_value=ws), \
                mock.patch.object(autocmd.hosts, "load", return_value=({"active": "wsl-a"}, None)), \
                mock.patch.object(friendly, "report") as reported, mock.patch("sys.stdout") as out:
            code = autocmd.cli.COMMANDS["runner sweep"].handler(argparse.Namespace(repo="org/app", all=False))
        self.assertEqual(code, 0)
        self.assertFalse(reported.called)
        self.assertFalse(ws.settings_at.called)
        self.assertIn("org/app: standby host; the active host (wsl-a) sweeps", "".join(c.args[0] for c in out.write.call_args_list))


class DashboardFallbackTest(unittest.TestCase):
    LOCK = {"version": "release-9", "checksum": "sha256:" + "0" * 64}

    def test_a_failure_to_cache_or_start_the_pinned_kit_serves_with_this_kit_instead_of_crash_looping(self):
        from kit import dashboard
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, True)
        cases = ((mock.patch.object(runner, "judge_path", side_effect=PermissionError("judges folder not writable")), mock.patch.object(dashboard.os, "execve")),
                 (mock.patch.object(runner, "judge_path", return_value="/judges/x.pyz"), mock.patch.object(dashboard.os, "execve", side_effect=OSError("exec format error"))))
        for judge, execv in cases:
            with mock.patch.object(runner, "running_pyz", return_value="/k.pyz"), \
                    mock.patch.object(dashboard.hostmod, "load", return_value=mock.Mock(state_dir=lambda: state)), \
                    mock.patch.object(runner, "pinned_for_host", return_value=(self.LOCK, b"x")), judge, execv, \
                    mock.patch("sys.stderr") as err:
                dashboard.hand_over_to_pinned(["dashboard", "--serve"])
            self.assertIn("; serving with kit", "".join(c.args[0] for c in err.write.call_args_list))

    def test_a_pinned_kit_that_exits_right_after_the_hand_over_is_not_handed_over_to_again(self):
        from kit import dashboard
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, True)
        host = mock.Mock(state_dir=lambda: state)
        with mock.patch.object(runner, "running_pyz", return_value="/k.pyz"), mock.patch.object(dashboard.hostmod, "load", return_value=host), \
                mock.patch.object(runner, "pinned_for_host", return_value=(self.LOCK, b"x")), \
                mock.patch.object(runner, "judge_path", return_value="/judges/x.pyz"), \
                mock.patch.object(dashboard.os, "execve") as execv, mock.patch("sys.stderr") as err:
            dashboard.hand_over_to_pinned(["dashboard", "--serve"])
            self.assertEqual(execv.call_count, 1)
            self.assertEqual(dashboard.hand_over_to_pinned(["dashboard", "--serve"]), self.LOCK["checksum"])
            self.assertEqual(execv.call_count, 1, "the restart right after a hand-over serves with this kit")
            with mock.patch.object(dashboard.time, "time", return_value=time.time() + dashboard.HAND_OVER_RETRY_SECONDS + 1):
                dashboard.hand_over_to_pinned(["dashboard", "--serve"])
            self.assertEqual(execv.call_count, 2, "a restart later hands over again")
            other = dict(self.LOCK, checksum="sha256:" + "1" * 64)
            with mock.patch.object(runner, "pinned_for_host", return_value=(other, b"x")):
                dashboard.hand_over_to_pinned(["dashboard", "--serve"])
            self.assertEqual(execv.call_count, 3, "a new pin hands over at once")
        self.assertIn("exited within 120s of the last hand-over", "".join(c.args[0] for c in err.write.call_args_list))

    def test_any_failure_before_the_hand_over_serves_with_this_kit(self):
        from kit import dashboard
        for patch in (mock.patch.object(dashboard.hostmod, "load", side_effect=ValueError("bad host file")),
                      mock.patch.object(runner, "pinned_for_host", side_effect=RuntimeError("git crashed"))):
            with mock.patch.object(runner, "running_pyz", return_value="/k.pyz"), mock.patch.object(dashboard.hostmod, "load"), \
                    patch, mock.patch("sys.stderr") as err:
                self.assertIsNone(dashboard.hand_over_to_pinned(["dashboard", "--serve"]))
            self.assertIn("; serving with kit", "".join(c.args[0] for c in err.write.call_args_list))

    def test_a_failed_first_look_at_the_pin_does_not_stop_the_service(self):
        from kit import dashboard
        server, changed = mock.Mock(), dashboard.threading.Event()
        moved = dict(self.LOCK, checksum="sha256:" + "1" * 64)
        with mock.patch.object(runner, "running_pyz", return_value="/k.pyz"), \
                mock.patch.object(runner, "running_checksum", return_value=self.LOCK["checksum"]), \
                mock.patch.object(dashboard, "current_pin", side_effect=[ValueError("bad kit.lock"), dict(self.LOCK), moved]), \
                mock.patch("sys.stderr"):
            dashboard.watch_pin(server, 0.01, changed)
            self.assertTrue(changed.wait(2))

    def test_a_pin_that_moves_right_after_the_hand_over_still_restarts_the_service(self):
        from kit import dashboard
        server, changed = mock.Mock(), dashboard.threading.Event()
        moved = dict(self.LOCK, checksum="sha256:" + "1" * 64)
        with mock.patch.object(runner, "running_pyz", return_value="/k.pyz"), \
                mock.patch.object(dashboard, "current_pin", return_value=moved), mock.patch("sys.stderr"):
            dashboard.watch_pin(server, 0.01, changed, started=self.LOCK["checksum"])
            self.assertTrue(changed.wait(2))

    def test_the_hand_over_reports_the_pin_it_decided_on(self):
        from kit import dashboard
        with mock.patch.object(runner, "running_pyz", return_value="/k.pyz"), mock.patch.object(dashboard.hostmod, "load"), \
                mock.patch.object(runner, "pinned_for_host", return_value=(self.LOCK, b"x")), \
                mock.patch.object(runner, "judge_path", return_value=None):
            self.assertEqual(dashboard.hand_over_to_pinned(["dashboard", "--serve"]), self.LOCK["checksum"])

    def test_the_watcher_survives_an_unexpected_error(self):
        from kit import dashboard
        moved = dict(self.LOCK, checksum="sha256:" + "1" * 64)
        server, changed = mock.Mock(), dashboard.threading.Event()
        with mock.patch.object(runner, "running_pyz", return_value="/k.pyz"), \
                mock.patch.object(dashboard, "current_pin", side_effect=[dict(self.LOCK), RuntimeError("git crashed"), moved]), \
                mock.patch("sys.stderr") as err:
            dashboard.watch_pin(server, 0.01, changed)
            self.assertTrue(changed.wait(2))
        self.assertIn("pin check failed (git crashed)", "".join(c.args[0] for c in err.write.call_args_list))

    def test_the_watcher_restarts_only_when_the_pin_moves_from_the_one_at_start(self):
        from kit import dashboard
        pins = [(self.LOCK, b"x")]
        server = mock.Mock()
        changed = dashboard.threading.Event()
        server.shutdown.side_effect = lambda: None
        with mock.patch.object(runner, "running_pyz", return_value="/k.pyz"), \
                mock.patch.object(runner, "running_checksum", return_value="sha256:launcher"), \
                mock.patch.object(runner, "pinned_for_host", side_effect=lambda host: pins[-1]), mock.patch("sys.stderr"):
            dashboard.watch_pin(server, 0.01, changed)
            time.sleep(0.2)
            self.assertFalse(changed.is_set(), "a failed hand-over leaves the launcher running; the same pin is no reason to restart")
            pins.append((dict(self.LOCK, version="release-10", checksum="sha256:" + "1" * 64), b"y"))
            self.assertTrue(changed.wait(2))
        server.shutdown.assert_called_once_with()


class JudgeCacheTest(unittest.TestCase):
    def test_a_kit_without_the_certified_pin_rule_is_never_handed_over_to(self):
        with tempfile.TemporaryDirectory() as state, mock.patch.object(runner, "running_checksum", return_value="sha256:other"), \
                mock.patch("sys.stderr") as err:
            for data in (b"not a zip", self._older_archive()):
                self.assertIsNone(runner.judge_path({"checksum": lockfile.checksum(data), "version": "release-5"}, data, state))
        self.assertIn("(release-5) predates following only a kit the gate let through", "".join(c.args[0] for c in err.write.call_args_list))

    @staticmethod
    def _older_archive() -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("kit/__init__.py", '"""an older kit; not follows-only-certified-pins"""\n')
            archive.writestr("kit/pinchain.py", "")
        return buffer.getvalue()

    def test_the_hand_over_flag_does_not_reach_the_kits_own_child_processes(self):
        script = "import os, sys; sys.path.insert(0, sys.argv[1]); from kit import runner; print(runner.WAS_HANDED_OVER, os.environ.get(runner.HANDED_OVER))"
        src = os.path.dirname(os.path.dirname(os.path.abspath(runner.__file__)))
        proc = subprocess.run([sys.executable, "-c", script, src], env=dict(os.environ, **{runner.HANDED_OVER: "1"}),
                              capture_output=True, text=True, check=True)
        self.assertEqual(proc.stdout.split(), ["True", "None"])

    def test_a_kit_that_was_handed_over_to_never_hands_over_again(self):
        data = kit_archive(b"another kit")
        with tempfile.TemporaryDirectory() as state, mock.patch.object(runner, "running_checksum", return_value="sha256:other"), \
                mock.patch.object(runner, "WAS_HANDED_OVER", True), mock.patch("sys.stderr") as err:
            self.assertIsNone(runner.judge_path({"checksum": lockfile.checksum(data), "version": "release-9"}, data, state))
        self.assertIn("would hand over again to release-9", "".join(c.args[0] for c in err.write.call_args_list))

    def test_a_built_kit_declares_the_rule(self):
        with open(pyz("release-2"), "rb") as handle:
            self.assertTrue(runner.follows_only_certified_pins(handle.read()))

    def test_a_cached_judge_that_was_changed_is_written_again(self):
        data = kit_archive(b"the pinned kit")
        lock = {"checksum": lockfile.checksum(data)}
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, True)
        with mock.patch.object(runner, "running_checksum", return_value="sha256:other"):
            path = runner.judge_path(lock, data, state)
            with open(path, "wb") as handle:
                handle.write(b"tampered")
            self.assertEqual(runner.judge_path(lock, data, state), path)
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), data)


class JudgeCacheWritersTest(unittest.TestCase):
    def test_many_writers_at_once_never_leave_a_partial_judge(self):
        import threading
        data = kit_archive(os.urandom(4 << 20))
        lock = {"checksum": lockfile.checksum(data)}
        state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, state, True)
        failures = []

        def write() -> None:
            try:
                for _ in range(5):
                    path = runner.judge_path(lock, data, state)
                    with open(path, "rb") as handle:
                        if lockfile.checksum(handle.read()) != lock["checksum"]:
                            failures.append("partial judge")
            except Exception as exc:
                failures.append(repr(exc))
        with mock.patch.object(runner, "running_checksum", return_value="sha256:other"):
            writers = [threading.Thread(target=write) for _ in range(8)]
            for writer in writers:
                writer.start()
            for writer in writers:
                writer.join()
        self.assertEqual(failures, [])
        self.assertEqual(os.listdir(os.path.join(state, "judges")), [lock["checksum"].split(":", 1)[1] + ".pyz"])


class LauncherPinsDisagreeTest(unittest.TestCase):
    SOURCE = "https://github.com/org/kit/releases/download"

    def setUp(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.installed = os.path.join(folder, "kit.pyz")
        with open(self.installed, "wb") as handle:
            handle.write(b"launcher")
        self.rows = [mock.Mock(), mock.Mock()]
        self.rows[0].name, self.rows[1].name = "org/a", "org/b"
        self.host = mock.Mock(repos=lambda: self.rows, state_dir=lambda: tempfile.gettempdir())

    def pin(self, version, checksum, source=SOURCE, data=None):
        return {"version": version, "checksum": checksum, "source": source}, kit_archive(b"") if data is None else data

    def warnings_for(self, pins):
        def pinned(_host, row):
            if isinstance(pins[row.name], Exception):
                raise pins[row.name]
            return pins[row.name]
        with mock.patch.object(runner, "pinned_for_repo", side_effect=pinned):
            return launcher.warnings(self.host, self.installed)

    def test_repos_that_pin_different_kits_get_no_install_line(self):
        out = self.warnings_for({"org/a": self.pin("release-6", "sha256:" + "6" * 64), "org/b": self.pin("release-7", "sha256:" + "7" * 64)})
        self.assertEqual(len(out), 1)
        self.assertIn("they disagree (org/a pins release-6, org/b pins release-7)", out[0])
        self.assertNotIn("sudo install", out[0])

    def test_a_repo_that_pins_the_launchers_own_kit_still_disagrees(self):
        out = self.warnings_for({"org/a": self.pin("release-6", "sha256:" + "6" * 64),
                                 "org/b": self.pin("release-5", lockfile.checksum(b"launcher"))})
        self.assertIn("they disagree (org/a pins release-6, org/b pins release-5)", out[0])
        self.assertNotIn("sudo install", out[0])

    def test_repos_that_agree_get_the_install_line(self):
        same = self.pin("release-6", "sha256:" + "6" * 64)
        out = self.warnings_for({"org/a": same, "org/b": same})
        self.assertIn("(org/a pins release-6, org/b pins release-6)", out[0])
        self.assertIn("sudo install", out[0])

    def test_a_kit_from_before_the_rule_gets_no_install_line(self):
        older = self.pin("release-6", "sha256:" + "6" * 64, data=JudgeCacheTest._older_archive())
        out = self.warnings_for({"org/a": older, "org/b": older})
        self.assertIn("predates following only a kit the gate let through", out[0])
        self.assertNotIn("sudo install", out[0], "a launcher from before the rule would follow the tip again")

    def test_a_pin_without_a_source_gets_no_install_line(self):
        same = self.pin("release-6", "sha256:" + "6" * 64, source="")
        out = self.warnings_for({"org/a": same, "org/b": same})
        self.assertIn("kit.lock names no source, or a version or checksum that is not plain, so there is no by-hand download line", out[0])
        self.assertNotIn("<release folder>", out[0])

    def test_a_repo_whose_pin_is_unknown_withholds_the_install_line(self):
        out = self.warnings_for({"org/a": self.pin("release-6", "sha256:" + "6" * 64), "org/b": PermissionError("denied")})
        self.assertEqual(len(out), 2)
        self.assertIn("cannot read the kit org/b pins: denied", out[0])
        self.assertIn("what org/b pins is not known (not readable, or not polled yet), so no install line is printed", out[1])
        self.assertNotIn("sudo install", out[1])

    def test_a_repo_not_polled_yet_withholds_the_install_line(self):
        with tempfile.TemporaryDirectory() as state:
            os.makedirs(os.path.join(state, "org_a", "repo"))
            self.host = mock.Mock(repos=lambda: self.rows, state_dir=lambda: state)
            with mock.patch.object(runner, "slug", side_effect=lambda name: name.replace("/", "_")):
                out = self.warnings_for({"org/a": self.pin("release-6", "sha256:" + "6" * 64), "org/b": None})
        self.assertEqual(len(out), 1)
        self.assertIn("what org/b pins is not known", out[0])
        self.assertNotIn("sudo install", out[0])

    def test_unreadable_pins_are_warnings(self):
        out = self.warnings_for({"org/a": PermissionError("denied"), "org/b": PermissionError("denied")})
        self.assertEqual(len(out), 2)
        self.assertIn("cannot read the kit org/a pins: denied", out[0])

    def test_a_clone_git_refuses_is_a_warning(self):
        with tempfile.TemporaryDirectory() as state:
            os.makedirs(os.path.join(state, "org_a", "repo"))
            host = mock.Mock(repos=lambda: self.rows[:1], state_dir=lambda: state)
            with mock.patch.object(runner, "pinned_for_repo", return_value=None), mock.patch.object(runner, "slug", return_value="org_a"):
                out = launcher.warnings(host, self.installed)
        self.assertEqual(len(out), 1)
        self.assertIn("git could not read org/a's state clone", out[0])

    def test_a_clone_git_can_read_that_is_not_fetched_yet_is_not_a_warning(self):
        with tempfile.TemporaryDirectory() as state:
            git(["init", "-q", os.path.join(state, "org_a", "repo")], state)
            host = mock.Mock(repos=lambda: self.rows[:1], state_dir=lambda: state)
            with mock.patch.object(runner, "pinned_for_repo", return_value=None), mock.patch.object(runner, "slug", return_value="org_a"):
                self.assertEqual(launcher.warnings(host, self.installed), [])


class FirstRepoTest(unittest.TestCase):
    def test_the_dashboard_follows_the_first_repo_it_can_run(self):
        host = mock.Mock(repos=lambda: ["broken", "good", "later"])
        good = ({"version": "release-9", "checksum": "sha256:9"}, b"x")
        outcomes = {"broken": errors.KitError("broken: bad checksum"), "good": good, "later": None}

        def pinned(_host, row):
            if isinstance(outcomes[row], Exception):
                raise outcomes[row]
            return outcomes[row]
        with mock.patch.object(runner, "pinned_for_repo", side_effect=pinned):
            self.assertEqual(runner.pinned_for_host(host), good)
            outcomes["good"] = None
            with self.assertRaises(errors.KitError):
                runner.pinned_for_host(host)


class ServiceRestartTest(unittest.TestCase):
    def test_the_dashboard_service_is_restarted_after_any_exit_and_runs_as_the_gatekeeper(self):
        for name in ("macos", "linux"):
            files, _ = hostsetup.host_os(name, {"runner": "r", "gatekeeper": "g", "reviewer": "v"}).job_files("python3")
            unit = [text for path, text in files.items() if "dashboard" in path][0]
            self.assertTrue("<key>KeepAlive</key><true/>" in unit or "Restart=always" in unit, unit)
            self.assertTrue("<key>UserName</key><string>g</string>" in unit or "User=g" in unit, unit)


class PinnedKitJobsTest(SandboxTest):
    def test_merge_ready_skips_an_older_pin_without_running_it(self):
        pin(self.sb, "release-5", kit_path=kit_without_the_certified_pin_rule())
        proc = job(self.sb, ["runner", "merge-ready"])
        self.assertEqual(proc.stdout.strip(), "org/app: skipping merge-ready, pinned kit release-5 lacks this job")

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

    def test_a_kit_older_than_following_certified_pins_is_not_handed_over_to(self):
        sb = self.sb
        pin(sb, "release-5", kit_path=kit_without_the_certified_pin_rule())
        proc = job(sb, ["runner", "maintenance"])
        self.assertNotIn("hands over", proc.stdout)
        self.assertIn("the kit main pins (release-5) predates following only a kit the gate let through", proc.stderr)
        self.assertIn("org/app: kit release-1\n", proc.stdout)
        self.assertIn("org/app: no maintenance bot due", proc.stdout)

    def test_the_pinned_kit_runs_its_job_itself(self):
        out = job(self.sb, ["runner", "maintenance"]).stdout
        self.assertNotIn("hands over", out)
        self.assertIn("org/app: kit release-1\n", out)

    def test_the_sweep_never_runs_a_kit_main_pins_and_a_broken_pin_cannot_turn_it_off(self):
        sb = self.sb
        for version, lock_version in (("release-2", ""), ("release-2", "release-1")):
            pin(sb, version, lock_version=lock_version)
            proc = job(sb, ["runner", "sweep"])
            self.assertNotIn("hands over", proc.stdout)
            self.assertNotIn("refusing", proc.stdout + proc.stderr)
            self.assertIn("org/app: kit release-1\n", proc.stdout)
            self.assertIn("org/app: ", proc.stdout.split("org/app: kit release-1\n", 1)[1])

    def test_the_audit_never_runs_a_kit_main_pins(self):
        sb = self.sb
        for version, lock_version in (("release-2", ""), ("release-2", "release-1")):
            pin(sb, version, lock_version=lock_version)
            proc = job(sb, ["audit"], check=False)
            self.assertIn("org/app:", proc.stdout, proc.stderr)
            self.assertTrue("PASS: no unexpected main writers" in proc.stdout or "FAIL: resolve every FLAG" in proc.stdout, proc.stdout)
            self.assertNotIn("hands over", proc.stdout + proc.stderr)
            self.assertNotIn("refusing", proc.stdout + proc.stderr)
            self.assertNotIn("kit release-2", proc.stdout + proc.stderr)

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
            self.assertEqual(launcher.warnings(host, pyz("release-2")), [], "no state clone yet: nothing to compare")
            sb.poll()
            self.assertIn("kit.lock names no source, or a version or checksum that is not plain, so there is no by-hand download line", launcher.warnings(host, pyz("release-2"))[0])
            self.assertIn("host update-launcher", launcher.warnings(host, pyz("release-2"))[0])
            pin(sb, "release-1", source="https://github.com/org/kit/releases/download")
            sb.poll()
            warning = launcher.warnings(host, pyz("release-2"))
            self.assertEqual(len(warning), 1)
            self.assertIn("is not release-1 (org/app pins release-1).", warning[0])
            self.assertIn("the sweep and the audit still run this old launcher, so update it", warning[0])
            self.assertNotIn("nothing is stale", warning[0])
            self.assertIn("chosen by whoever merged to main, and this check does not review it", warning[0])
            self.assertIn("sudo install -m 755 \"$d/kit.pyz\" %s.new" % pyz("release-2"), warning[0])
            self.assertEqual(launcher.warnings(host, pyz("release-1")), [])
            self.assertEqual(launcher.warnings(host, os.path.join(sb.dir, "missing.pyz")), [])
            repo_dir = os.path.join(sb.dir, "hosts", "wsl-a", "state", "org_app", "repo")
            os.chmod(repo_dir, 0)
            try:
                self.assertIn("cannot read org/app's state clone", launcher.warnings(host, pyz("release-2"))[0])
            finally:
                os.chmod(repo_dir, 0o755)
            pin(sb, "release-2", lock_version="release-1")
            sb.poll(check=False)
            self.assertIn("refusing to run it", launcher.warnings(host, pyz("release-1"))[0])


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
        self.assertEqual(first.returncode, 75, "a non-zero exit, so even an on-failure restart rule restarts it")
        os.remove(os.path.join(sb.dir, "dash", "url.txt"))
        second = self.serve(port)
        self.assertEqual(self.version(port), "release-2", "the launcher (release-1) handed the restarted service to release-2")
        second.terminate()
        _, err = second.communicate(timeout=30)
        self.assertIn("dashboard: kit release-1 hands over to release-2, the kit main pins", err)

    def test_a_pinned_kit_that_fails_its_checksum_is_not_run_and_the_dashboard_keeps_serving(self):
        sb = self.sb
        pin(sb, "release-2", lock_version="release-1")
        sb.poll(check=False)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        proc = self.serve(port)
        self.assertEqual(self.version(port), "release-1")
        proc.terminate()
        _, err = proc.communicate(timeout=30)
        self.assertIn("does not match the checksum in kit.lock; refusing to run it; serving with kit release-1", err)


if __name__ == "__main__":
    unittest.main()
