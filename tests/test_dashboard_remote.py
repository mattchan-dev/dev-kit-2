"""`kit dashboard` opens from anywhere: sudo fallback, the address on its own line, --print-url, --remote over an ssh
tunnel and --via-tailscale. Fake ssh, sudo, tailscale and browser (tests/proofs/remote_fakes.py); no real users or network."""
import contextlib
import http.server
import io
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from unittest import mock

import harness

sys.path.insert(0, os.path.join(harness.ROOT, "tests", "proofs"))

import remote_fakes
from kit import dashboard, errors, friendly

SRC = os.path.join(harness.ROOT, "src")
TOKEN = "fakeTokenForTheDashboardTests_0123"
FAKE_USERS = {"runner": "kit-fake-runner", "gatekeeper": "kit-fake-gatekeeper", "reviewer": "kit-fake-reviewer"}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class FakeDashboard:
    """Answers like the kit dashboard: 403 `token needed` without the token, a page with it."""

    def __init__(self, token: str = TOKEN):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                ok = ("token=" + token) in self.path
                self.send_response(200 if ok else 403)
                self.end_headers()
                self.wfile.write(b"<h1>kit dashboard</h1>" if ok else b"token needed")

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class PromptWatcher(io.StringIO):
    """This terminal: marks when the remote sudo prompt (no newline, waiting for a password) reaches it."""

    def __init__(self, seen_file):
        super().__init__()
        self.seen_file = seen_file

    def write(self, text):
        if "password for" in self.getvalue() + text:
            open(self.seen_file, "w").close()
        return super().write(text)


class Base(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="kit-dash-remote-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.dash = FakeDashboard()
        self.addCleanup(self.dash.close)
        self.url = "http://127.0.0.1:%d/?token=%s" % (self.dash.port, TOKEN)
        self.service_file = os.path.join(self.work, "service-url.txt")
        with open(self.service_file, "w") as handle:
            handle.write(self.url + "\n")
        self.opened = []

    def opener(self, result):
        return lambda url: self.opened.append(url) or result

    def fakes(self, **kwargs):
        env = remote_fakes.make_fakes(self.work, self.service_file, **kwargs)
        self.addCleanup(remote_fakes.stop_forwarders, self.work)
        own = os.path.join(self.work, "own-dashboard")
        os.makedirs(own, exist_ok=True)
        patches = [mock.patch.dict(os.environ, dict(env, KIT_DASHBOARD_DIR=own)),
                   mock.patch.object(friendly, "kit_users", return_value=FAKE_USERS),
                   mock.patch.object(friendly, "homes_of", return_value=[os.path.join(self.work, "no-such-home")])]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def capture(self, call, err=None):
        out, err = io.StringIO(), err or io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = call()
        return code, out.getvalue(), err.getvalue()


class LocalTest(Base):
    def test_sudo_fallback_reads_the_service_bookmark_and_prints_the_address(self):
        self.fakes()
        code, out, err = self.capture(lambda: dashboard.open_running(self.dash.port, self.opener(False)))
        self.assertEqual(code, 0)
        self.assertEqual(self.opened, [self.url])
        self.assertIn("\n  %s\n" % self.url, out)
        self.assertIn("runs as kit-fake-gatekeeper", err)
        sudo = [c for c in remote_fakes.calls(self.work) if c[0] == "sudo"]
        self.assertEqual(sudo, [["sudo", "-u", "kit-fake-gatekeeper", "cat",
                                 os.path.join(self.work, "no-such-home", ".config", "kit-dashboard", "url.txt")]])

    def test_the_address_is_printed_even_when_the_browser_opened(self):
        self.fakes()
        code, out, _ = self.capture(lambda: dashboard.open_running(self.dash.port, self.opener(True)))
        self.assertEqual(code, 0)
        self.assertIn("Opened it in your browser", out)
        self.assertEqual(out.splitlines()[-1], "  " + self.url)

    def test_print_url_prints_only_the_address_and_opens_nothing(self):
        self.fakes()
        code, out, _ = self.capture(lambda: dashboard.open_running(self.dash.port, self.opener(True), print_url=True))
        self.assertEqual((code, out, self.opened), (0, self.url + "\n", []))

    def test_a_wrong_token_from_sudo_is_not_trusted(self):
        with open(self.service_file, "w") as handle:
            handle.write("http://127.0.0.1:1/?token=wrongToken\n")
        self.fakes()
        code, out, _ = self.capture(lambda: dashboard.open_running(self.dash.port, self.opener(True)))
        self.assertEqual(code, 0)
        self.assertIn('"$(sudo cat ', out)
        self.assertNotIn("wrongToken", out)
        self.assertEqual(self.opened, [])
        with self.assertRaises(errors.KitError) as caught:
            self.capture(lambda: dashboard.open_running(self.dash.port, self.opener(True), print_url=True))
        self.assertIn("sudo cat", str(caught.exception))

    def test_the_cli_print_url_writes_only_the_address_to_stdout(self):
        own = os.path.join(self.work, "cli-dashboard")
        os.makedirs(own)
        with open(os.path.join(own, "url.txt"), "w") as handle:
            handle.write(self.url + "\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith("KIT_")}
        env.update(PYTHONPATH=SRC, HOME=self.work, KIT_DASHBOARD_DIR=own, KIT_HOST_CONFIG=os.path.join(self.work, "none"),
                   **harness.fake_os_users(self.work, {}))
        run = lambda *extra: subprocess.run([sys.executable, "-m", "kit", "dashboard", "--print-url"] + list(extra), cwd=SRC, env=env,
                                            capture_output=True, text=True, timeout=60)
        good = run("--port", str(self.dash.port))
        self.assertEqual((good.returncode, good.stdout), (0, self.url + "\n"), good.stderr)
        idle = run("--port", str(free_port()))
        self.assertNotEqual(idle.returncode, 0)
        self.assertEqual(idle.stdout, "")
        self.assertIn("no dashboard is running", idle.stderr)
        lone = run("--via-tailscale")
        self.assertNotEqual(lone.returncode, 0)
        self.assertIn("go with --remote", lone.stderr)


class RemoteTest(Base):
    def open_remote(self, local_port, err=None, **kwargs):
        options = dict(remote_kit=None, via_tailscale=False, tailscale_host=None, print_url=False)
        options.update(kwargs)
        return self.capture(err=err, call=lambda: dashboard.open_remote("tester@thinkpad", self.dash.port, local_port, options["remote_kit"],
                                                          options["via_tailscale"], options["tailscale_host"], options["print_url"],
                                                          self.opener(True)))

    def ssh_calls(self):
        return [c for c in remote_fakes.calls(self.work) if c[0] == "ssh"]

    def test_remote_opens_the_thinkpad_dashboard_through_a_tunnel_and_reuses_it(self):
        seen = os.path.join(self.work, "prompt-seen")
        self.fakes(prompt_seen_file=seen)
        local = free_port()
        code, out, err = self.open_remote(local, err=PromptWatcher(seen))
        local_url = "http://127.0.0.1:%d/?token=%s" % (local, TOKEN)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.opened, [local_url])
        self.assertEqual(out.splitlines()[-1], "  " + local_url)
        self.assertIn("[sudo] password for tester:", err, "the remote sudo prompt reaches this terminal while sudo waits")
        self.assertNotIn(TOKEN, err)
        self.assertIn(b"kit dashboard", urllib.request.urlopen(local_url, timeout=10).read())
        calls = self.ssh_calls()
        self.assertEqual(calls[0], ["ssh", "-t", "--", "tester@thinkpad", "kit dashboard --print-url --port %d" % self.dash.port])
        self.assertEqual(calls[1], ["ssh", "-f", "-N", "-o", "ExitOnForwardFailure=yes", "-L",
                                    "%d:127.0.0.1:%d" % (local, self.dash.port), "--", "tester@thinkpad"])
        code, out, err = self.open_remote(local, print_url=True)
        self.assertEqual((code, out), (0, local_url + "\n"))
        self.assertIn("Reusing the tunnel", err)
        self.assertEqual(len([c for c in self.ssh_calls() if "-L" in c]), 1, "the second run starts no new tunnel")

    def test_no_open_with_remote_prints_the_address_and_opens_no_browser(self):
        self.fakes()
        local = free_port()
        env = dict(os.environ, PYTHONPATH=SRC, HOME=self.work, KIT_HOST_CONFIG=os.path.join(self.work, "none"),
                   **harness.fake_os_users(self.work, {}))
        proc = subprocess.run([sys.executable, "-m", "kit", "dashboard", "--remote", "tester@thinkpad", "--port", str(self.dash.port),
                               "--local-port", str(local), "--no-open"], cwd=SRC, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(proc.stdout.endswith("Open it in a browser on this machine:\n  http://127.0.0.1:%d/?token=%s\n" % (local, TOKEN)))
        self.assertFalse(os.path.exists(os.path.join(self.work, "opened.txt")), "--no-open never starts a browser")

    def test_notes_reach_a_shared_log_before_the_address_even_when_stderr_is_buffered(self):
        self.fakes(serve_port="")
        local = free_port()
        env = dict(os.environ, PYTHONPATH=SRC, HOME=self.work, KIT_HOST_CONFIG=os.path.join(self.work, "none"),
                   **harness.fake_os_users(self.work, {}))
        buffered = ("import io, runpy, sys; sys.stderr = io.TextIOWrapper(open(2, 'wb', closefd=False), line_buffering=False); "
                    "sys.argv = ['kit'] + sys.argv[1:]; runpy.run_module('kit', run_name='__main__')")
        for extra, note, address in ((["--local-port", str(local)], "Started a tunnel", "http://127.0.0.1:%d/" % local),
                                     (["--via-tailscale"], "tailscale serve --bg", "https://%s/" % remote_fakes.TAILNET_NAME)):
            proc = subprocess.run([sys.executable, "-c", buffered, "dashboard", "--remote", "tester@thinkpad", "--port", str(self.dash.port),
                                   "--no-open"] + extra, cwd=SRC, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, timeout=60)
            self.assertIn(note, proc.stdout)
            self.assertLess(proc.stdout.index(note), proc.stdout.index(address), proc.stdout)

    def test_remote_tries_the_kit_pyz_when_kit_is_not_on_path(self):
        self.fakes(kit_on_path=False)
        code, _, err = self.open_remote(free_port())
        self.assertEqual(code, 0, err)
        commands = [c[4] for c in self.ssh_calls() if c[1] == "-t"]
        self.assertEqual(commands, ["kit dashboard --print-url --port %d" % self.dash.port,
                                    "python3 /usr/local/lib/kit/kit.pyz dashboard --print-url --port %d" % self.dash.port])

    def test_remote_kit_names_the_command(self):
        self.fakes(kit_on_path=False)
        code, _, err = self.open_remote(free_port(), remote_kit="python3 /usr/local/lib/kit/kit.pyz")
        self.assertEqual(code, 0, err)
        self.assertEqual([c[4] for c in self.ssh_calls() if c[1] == "-t"],
                         ["python3 /usr/local/lib/kit/kit.pyz dashboard --print-url --port %d" % self.dash.port])

    def test_a_remote_without_kit_says_what_to_pass(self):
        self.fakes(kit_on_path=False)
        with self.assertRaises(errors.KitError) as caught:
            self.open_remote(free_port(), remote_kit="kit")
        self.assertIn("--remote-kit", str(caught.exception))

    def test_via_tailscale_builds_the_tailnet_address_and_starts_no_tunnel(self):
        self.fakes(serve_port=str(self.dash.port))
        code, out, err = self.open_remote(free_port(), via_tailscale=True)
        url = "https://%s/?token=%s" % (remote_fakes.TAILNET_NAME, TOKEN)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.opened, [url])
        self.assertEqual(out.splitlines()[-1], "  " + url)
        self.assertFalse([c for c in self.ssh_calls() if "-L" in c])
        code, out, _ = self.open_remote(free_port(), via_tailscale=True, tailscale_host="tp.example.ts.net", print_url=True)
        self.assertEqual((code, out), (0, "https://tp.example.ts.net/?token=%s\n" % TOKEN))

    def test_via_tailscale_hints_when_serve_is_not_set_up(self):
        self.fakes()
        code, out, err = self.open_remote(free_port(), via_tailscale=True)
        self.assertEqual(code, 1)
        self.assertEqual(self.opened, [])
        self.assertIn("tailscale serve --bg %d" % self.dash.port, err)
        self.assertIn("https://%s/?token=" % remote_fakes.TAILNET_NAME, out)


if __name__ == "__main__":
    unittest.main()
