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
PEM = "-----BEGIN %s-----\nFAKEKEYMATERIAL\n-----END %s-----\n" % (KEY_LABEL, KEY_LABEL)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class FakeGitHub(http.server.BaseHTTPRequestHandler):
    seen = {}

    def log_message(self, *_a):
        return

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
            out = json.dumps({"id": 424242, "slug": "kit-gatekeeper", "pem": PEM, "client_id": "Iv1.x"}).encode()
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
        self.env = dict(os.environ, KIT_HOST_CONFIG=self.host)

    def tearDown(self):
        self.fake.shutdown()
        self.fake.server_close()

    def kit(self, *args, **kw):
        return subprocess.Popen([sys.executable, "-m", "kit"] + list(args), cwd=os.path.join(harness.ROOT, "src"), env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)

    def browser(self, port):
        for _ in range(100):
            try:
                page = urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=5).read().decode()
                break
            except OSError:
                time.sleep(0.05)
        form = Form()
        form.feed(page)
        data = urllib.parse.urlencode(form.fields).encode()
        return urllib.request.urlopen(form.action, data=data, timeout=10).read().decode()

    def test_manifest_flow_writes_the_key_0600_and_never_prints_it(self):
        key = os.path.join(self.dir, "gk", ".kit", "gatekeeper-app.pem")
        port = free_port()
        proc = self.kit("app", "create", "--org", "my-org", "--key-path", key, "--port", str(port), "--no-browser",
                        "--web", self.web, "--api", self.web, "--timeout", "30")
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

    def test_a_callback_with_the_wrong_state_is_refused(self):
        port = free_port()
        proc = self.kit("app", "create", "--org", "my-org", "--key-path", os.path.join(self.dir, "k.pem"), "--port", str(port),
                        "--no-browser", "--web", self.web, "--api", self.web, "--timeout", "3")
        time.sleep(0.5)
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
            proc = self.kit("app", "create", "--org", "my-org", "--port", str(sock.getsockname()[1]), "--no-browser")
            out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("pick another with --port", err)

    def test_set_app_fills_the_commented_row_and_is_idempotent(self):
        for _ in range(2):
            proc = self.kit("host", "set-app", "--app-id", "424242", "--installation-id", "99")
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
