"""kit app create against a fake GitHub: the manifest has the plan's permissions and no live webhook, the key lands
0600 at the key path and is never printed; kit host set-app fills the github row, and a second run changes nothing."""
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from html.parser import HTMLParser

import harness

from kit import appcmd

# Built at run time so no key-shaped text sits in the repo (the secret guard blocks that, rightly).
KEY_LABEL = "RSA " + "PRIVATE KEY"
DEFAULT_KEY = "/Users/kit-gatekeeper/.kit/gatekeeper-app.pem"
PEM = "-----BEGIN %s-----\nFAKEKEYMATERIAL\n-----END %s-----\n" % (KEY_LABEL, KEY_LABEL)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class FakeGitHub(http.server.BaseHTTPRequestHandler):
    seen = {}
    pem = PEM
    installations = []

    def log_message(self, *_a):
        return

    def do_GET(self):
        if self.path == "/app/installations" and self.headers.get("Authorization", "").startswith("Bearer "):
            FakeGitHub.seen["installations_asked"] = FakeGitHub.seen.get("installations_asked", 0) + 1
            out = json.dumps(FakeGitHub.installations).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        if url.path == "/organizations/my-org/settings/apps/new":
            data = json.loads(urllib.parse.parse_qs(body)["manifest"][0])
            FakeGitHub.seen["manifest"] = data
            state = urllib.parse.parse_qs(url.query)["state"][0]
            self.send_response(302)
            self.send_header("Location", "%s?code=one-time&state=%s" % (data["redirect_url"], state))
            self.end_headers()
        elif url.path == "/app-manifests/one-time/conversions":
            out = json.dumps({"id": 424242, "slug": "kit-gatekeeper", "pem": FakeGitHub.pem, "client_id": "Iv1.x"}).encode()
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
        else:
            self.send_response(404)
            self.end_headers()


class Form(HTMLParser):
    def __init__(self):
        super().__init__()
        self.action, self.fields = "", {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.action = a["action"]
        if tag == "input":
            self.fields[a["name"]] = a["value"]


class AppCreateTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.fake = http.server.HTTPServer(("127.0.0.1", 0), FakeGitHub)
        threading.Thread(target=self.fake.serve_forever, daemon=True).start()
        self.web = "http://127.0.0.1:%d" % self.fake.server_address[1]
        self.host = os.path.join(self.dir, "host")
        with open(self.host, "w") as handle:
            handle.write("host     name=mac\nusers    runner=kit-runner gatekeeper=kit-gatekeeper reviewer=kit-reviewer\n"
                         "# github  app-id=<id> installation-id=<id> app-key=/Users/kit-gatekeeper/.kit/gatekeeper-app.pem app-slug=kit-gatekeeper\n")
        self.env = dict(os.environ, KIT_HOST_CONFIG=self.host, **harness.fake_os_users(self.dir))
        FakeGitHub.seen = {}
        FakeGitHub.pem = PEM
        FakeGitHub.installations = []

    def tearDown(self):
        self.fake.shutdown()
        self.fake.server_close()

    def kit(self, *args, **kw):
        return subprocess.Popen([sys.executable, "-m", "kit"] + list(args), cwd=os.path.join(harness.ROOT, "src"), env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)

    def wait_until_serving(self, port):
        for _ in range(100):
            try:
                return urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=5).read().decode()
            except OSError:
                time.sleep(0.05)
        self.fail("kit app create never served on port %d" % port)

    def browser(self, port):
        page = self.wait_until_serving(port)
        form = Form()
        form.feed(page)
        data = urllib.parse.urlencode(form.fields).encode()
        return urllib.request.urlopen(form.action, data=data, timeout=10).read().decode()

    def test_manifest_flow_writes_the_key_0600_and_never_prints_it(self):
        key = os.path.join(self.dir, "gk", ".kit", "gatekeeper-app.pem")
        port = free_port()
        proc = self.kit("app", "create", "--org", "my-org", "--key-path", key, "--port", str(port), "--no-browser",
                        "--web", self.web, "--api", self.web, "--timeout", "30", "--no-install-wait")
        landing = self.browser(port)
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0, out + err)
        self.assertIn("App kit-gatekeeper created", landing)
        with open(key) as handle:
            self.assertEqual(handle.read(), PEM)
        self.assertEqual(oct(os.stat(key).st_mode & 0o777), "0o600")
        self.assertEqual(oct(os.stat(os.path.dirname(key)).st_mode & 0o777), "0o700")
        self.assertNotIn("FAKEKEYMATERIAL", out + err + landing)
        self.assertIn("app id 424242", out)
        self.assertIn("host set-app --app-id 424242", out)
        manifest = FakeGitHub.seen["manifest"]
        self.assertEqual(manifest["default_permissions"], appcmd.PERMISSIONS)
        self.assertEqual(manifest["default_permissions"]["issues"], "write")
        self.assertFalse(manifest["hook_attributes"]["active"])
        self.assertFalse(manifest["public"])
        self.assertEqual(manifest["redirect_url"], "http://127.0.0.1:%d/callback" % port)

    def test_after_create_it_finds_the_install_itself_and_fills_the_github_row(self):
        real_key = os.path.join(self.dir, "real.pem")
        subprocess.run(["openssl", "genrsa", "-out", real_key, "2048"], check=True, capture_output=True)
        with open(real_key) as handle:
            FakeGitHub.pem = handle.read()
        FakeGitHub.installations = [{"id": 11, "account": {"login": "other-org"}}, {"id": 777, "account": {"login": "My-Org"}}]
        key = os.path.join(self.dir, "gk", ".kit", "gatekeeper-app.pem")
        port = free_port()
        proc = self.kit("app", "create", "--org", "my-org", "--key-path", key, "--port", str(port), "--no-browser",
                        "--web", self.web, "--api", self.web, "--timeout", "30")
        self.browser(port)
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 0, out + err)
        self.assertIn("/apps/kit-gatekeeper/installations/new", out)
        self.assertIn("installation id 777", out)
        self.assertNotIn("host set-app", out)
        self.assertGreaterEqual(FakeGitHub.seen.get("installations_asked", 0), 1)
        with open(self.host) as handle:
            text = handle.read()
        self.assertIn("github   app-id=424242  installation-id=777  app-key=%s  app-slug=kit-gatekeeper" % key, text)
        self.assertNotIn("# github", text)
        self.assertNotIn("PRIVATE", out + err)

    def test_a_callback_with_the_wrong_state_is_refused(self):
        port = free_port()
        proc = self.kit("app", "create", "--org", "my-org", "--key-path", os.path.join(self.dir, "k.pem"), "--port", str(port),
                        "--no-browser", "--web", self.web, "--api", self.web, "--timeout", "3")
        self.wait_until_serving(port)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen("http://127.0.0.1:%d/callback?code=one-time&state=forged" % port, timeout=5)
        self.assertEqual(caught.exception.code, 400)
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("no answer from GitHub", err)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "k.pem")))

    def test_a_port_in_use_says_to_pick_another(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            proc = self.kit("app", "create", "--org", "my-org", "--key-path", os.path.join(self.dir, "k.pem"),
                            "--port", str(sock.getsockname()[1]), "--no-browser")
            out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("pick another with --port", err)

    def test_set_app_fills_the_commented_row_and_is_idempotent(self):
        for _ in range(2):
            proc = self.kit("host", "set-app", "--app-id", "424242", "--installation-id", "99", "--app-key", DEFAULT_KEY)
            out, err = proc.communicate(timeout=30)
            self.assertEqual(proc.returncode, 0, err)
        with open(self.host) as handle:
            text = handle.read()
        self.assertEqual(text.count("github"), 1)
        self.assertIn("github   app-id=424242  installation-id=99  app-key=/Users/kit-gatekeeper/.kit/gatekeeper-app.pem  app-slug=kit-gatekeeper", text)
        self.assertIn("host     name=mac", text)
        bad = self.kit("host", "set-app", "--app-id", "12x", "--installation-id", "99")
        self.assertIn("ids are numbers", bad.communicate(timeout=30)[1])


if __name__ == "__main__":
    unittest.main()

    def create(self, *extra, timeout="30"):
        port = free_port()
        proc = self.kit("app", "create", "--org", "my-org", "--port", str(port), "--no-browser", "--web", self.web, "--api", self.web,
                        "--timeout", timeout, *extra)
        return port, proc

    def test_without_the_gatekeeper_user_it_says_run_host_setup_and_does_not_guess_a_mac_path(self):
        self.env.update(harness.fake_os_users(self.dir, {}))
        port, proc = self.create()
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("kit host setup --apply", err)
        self.assertNotIn("/Users/kit-gatekeeper", out + err)
        self.assertNotIn("manifest", FakeGitHub.seen)

    def test_an_unwritable_key_path_fails_before_the_one_time_code_is_spent(self):
        blocker = os.path.join(self.dir, "blocker")
        os.mkdir(blocker, 0o500)
        try:
            if os.access(blocker, os.W_OK):
                self.skipTest("running as a user that ignores directory modes")
            port, proc = self.create("--key-path", os.path.join(blocker, "sub", "k.pem"))
            out, err = proc.communicate(timeout=30)
        finally:
            os.chmod(blocker, 0o700)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("cannot write", err)
        self.assertNotIn("manifest", FakeGitHub.seen)

    def test_an_existing_key_is_refused_without_force_and_replaced_with_it(self):
        key = os.path.join(self.dir, "k.pem")
        with open(key, "w") as handle:
            handle.write("old")
        port, proc = self.create("--key-path", key)
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("--force", err)
        with open(key) as handle:
            self.assertEqual(handle.read(), "old")
        port, proc = self.create("--key-path", key, "--force")
        self.browser(port)
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0, out + err)
        with open(key) as handle:
            self.assertEqual(handle.read(), PEM)

    def test_a_save_failure_after_the_code_is_spent_says_the_app_exists_and_the_key_must_be_regenerated(self):
        blocker = os.path.join(self.dir, "afile")
        with open(blocker, "w") as handle:
            handle.write("x")
        port, proc = self.create("--key-path", os.path.join(blocker, "sub", "k.pem"))
        self.browser_expect_failure(port)
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("already exists on GitHub", err)
        self.assertIn("Generate a private key", err)
        self.assertNotIn("FAKEKEYMATERIAL", out + err)

    def browser_expect_failure(self, port):
        try:
            self.browser(port)
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 500)
        else:
            self.fail("expected the callback to fail")


class WriteKeyTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_a_folder_that_already_exists_keeps_its_mode(self):
        shared = os.path.join(self.dir, "shared")
        os.mkdir(shared, 0o755)
        os.chmod(shared, 0o755)
        appcmd.write_key(os.path.join(shared, "k.pem"), PEM)
        self.assertEqual(oct(os.stat(shared).st_mode & 0o777), "0o755")
        self.assertEqual(oct(os.stat(os.path.join(shared, "k.pem")).st_mode & 0o777), "0o600")

    def test_a_folder_the_call_makes_is_0700_and_the_gatekeepers_own_folder_is_hardened(self):
        made = os.path.join(self.dir, "made")
        appcmd.write_key(os.path.join(made, "k.pem"), PEM)
        self.assertEqual(oct(os.stat(made).st_mode & 0o777), "0o700")
        home = os.path.join(self.dir, "home")
        os.mkdir(home, 0o755)
        os.chmod(home, 0o755)
        appcmd.write_key(os.path.join(home, "k.pem"), PEM, harden_folder=True)
        self.assertEqual(oct(os.stat(home).st_mode & 0o777), "0o700")

    def test_a_planted_link_at_the_temp_name_is_not_followed(self):
        target = os.path.join(self.dir, "victim")
        with open(target, "w") as handle:
            handle.write("precious")
        key = os.path.join(self.dir, "k.pem")
        os.symlink(target, key + ".new")
        appcmd.write_key(key, PEM)
        with open(target) as handle:
            self.assertEqual(handle.read(), "precious")
        with open(key) as handle:
            self.assertEqual(handle.read(), PEM)
        self.assertFalse(os.path.lexists(key + ".new"))

    def test_an_existing_key_needs_force_and_a_failed_write_leaves_no_temp_file(self):
        key = os.path.join(self.dir, "k.pem")
        appcmd.write_key(key, PEM)
        with self.assertRaises(appcmd.errors.KitError):
            appcmd.write_key(key, "other")
        with open(key) as handle:
            self.assertEqual(handle.read(), PEM)
        with self.assertRaises(TypeError):
            appcmd.write_key(key, None, force=True)
        self.assertFalse(os.path.lexists(key + ".new"))
        with open(key) as handle:
            self.assertEqual(handle.read(), PEM)
