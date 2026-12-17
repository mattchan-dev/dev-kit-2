"""OS users come from one module: with KIT_FAKE_OS_USERS kit sees exactly the fake users and admin flag, whoever runs
the tests and whichever real users exist; and no other module asks the machine directly."""
import ast
import json
import os
import tempfile
import unittest
from unittest import mock

import harness

from kit import errors, osusers

SRC_KIT = os.path.join(harness.ROOT, "src", "kit")


class FakeUsersTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def test_only_the_fake_users_exist(self):
        env = harness.fake_os_users(self.dir, {"kit-gatekeeper": "/srv/gk"})
        with mock.patch.dict(os.environ, env):
            self.assertEqual(osusers.home("kit-gatekeeper"), "/srv/gk")
            self.assertIsNone(osusers.entry("root"))
            self.assertIsNone(osusers.home("kit-runner"))
            self.assertIsNone(osusers.home(""))
            gatekeeper = osusers.entry("kit-gatekeeper")
            self.assertEqual(osusers.name_of(gatekeeper.uid), "kit-gatekeeper")
            self.assertEqual(osusers.name_of(1), "1")

    def test_admin_is_what_the_fake_says(self):
        for admin in (True, False):
            with mock.patch.dict(os.environ, harness.fake_os_users(self.dir, admin=admin)), \
                    mock.patch("os.geteuid", return_value=0 if not admin else 501):
                self.assertIs(osusers.is_admin(), admin)

    def test_the_default_fake_has_the_three_kit_users_under_the_folder(self):
        with mock.patch.dict(os.environ, harness.fake_os_users(self.dir)):
            for name in harness.KIT_USERS.values():
                self.assertEqual(osusers.home(name), os.path.join(self.dir, "home", name))

    def test_an_unreadable_fake_file_is_a_plain_error(self):
        with mock.patch.dict(os.environ, {osusers.FAKE_ENV: os.path.join(self.dir, "missing.json")}):
            with self.assertRaises(errors.KitError) as caught:
                osusers.is_admin()
        self.assertIn("missing.json", str(caught.exception))

    def test_a_fake_file_someone_else_owns_is_refused(self):
        env = harness.fake_os_users(self.dir, {"kit-gatekeeper": "/srv/gk"}, admin=True)
        with mock.patch.dict(os.environ, env), mock.patch("os.getuid", return_value=os.getuid() + 1):
            for lookup in (osusers.is_admin, lambda: osusers.home("kit-gatekeeper")):
                with self.assertRaises(errors.KitError) as caught:
                    lookup()
                self.assertIn("mode 600", str(caught.exception))

    def test_a_fake_file_others_can_write_is_refused(self):
        env = harness.fake_os_users(self.dir, {"kit-gatekeeper": "/srv/gk"})
        os.chmod(env[osusers.FAKE_ENV], 0o664)
        with mock.patch.dict(os.environ, env), self.assertRaises(errors.KitError):
            osusers.home("kit-gatekeeper")

    def test_the_harness_fake_is_accepted_under_a_group_writable_umask(self):
        old = os.umask(0o002)
        try:
            env = harness.fake_os_users(self.dir, {"kit-gatekeeper": "/srv/gk"})
        finally:
            os.umask(old)
        with mock.patch.dict(os.environ, env):
            self.assertEqual(osusers.home("kit-gatekeeper"), "/srv/gk")

    def test_a_fake_user_without_uid_gid_or_home_is_a_plain_error(self):
        for missing in ("uid", "gid", "home"):
            user = {"uid": 601, "gid": 601, "home": "/srv/gk"}
            del user[missing]
            path = os.path.join(self.dir, "fake-%s.json" % missing)
            harness.write_owner_only(path, json.dumps({"users": {"kit-gatekeeper": user}}))
            with mock.patch.dict(os.environ, {osusers.FAKE_ENV: path}):
                for lookup in (lambda: osusers.entry("kit-gatekeeper"), lambda: osusers.name_of(601)):
                    with self.assertRaises(errors.KitError) as caught:
                        lookup()
                    self.assertIn(missing, str(caught.exception))

    def test_a_broken_fake_record_is_a_plain_error_for_every_lookup(self):
        good = {"uid": 601, "gid": 601, "home": "/srv/gk"}
        broken = {"null record": None, "number record": 5, "text uid": dict(good, uid="abc"), "bool gid": dict(good, gid=True),
                  "negative uid": dict(good, uid=-1), "empty home": dict(good, home=""), "number home": dict(good, home=7)}
        for label, record in broken.items():
            path = os.path.join(self.dir, "broken.json")
            harness.write_owner_only(path, json.dumps({"users": {"kit-gatekeeper": good, "kit-runner": record}}))
            with mock.patch.dict(os.environ, {osusers.FAKE_ENV: path}):
                for lookup in (lambda: osusers.entry("kit-gatekeeper"), lambda: osusers.name_of(601), osusers.is_admin):
                    with self.assertRaises(errors.KitError, msg=label) as caught:
                        lookup()
                    self.assertIn("kit-runner", str(caught.exception), label)

    def test_a_fake_file_of_the_wrong_shape_is_a_plain_error(self):
        for label, data in {"list": [], "users list": {"users": []}, "admin text": {"admin": "yes", "users": {}}}.items():
            path = os.path.join(self.dir, "shape.json")
            harness.write_owner_only(path, json.dumps(data))
            with mock.patch.dict(os.environ, {osusers.FAKE_ENV: path}), self.assertRaises(errors.KitError, msg=label):
                osusers.is_admin()

    def test_without_the_fake_it_asks_the_machine(self):
        env = {k: v for k, v in os.environ.items() if k != osusers.FAKE_ENV}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(osusers.is_admin(), os.geteuid() == 0)
            self.assertIsNone(osusers.entry("kit-no-such-user-zz"))


def banned_uses(source, name="<source>"):
    found = []
    for node in ast.walk(ast.parse(source, name)):
        if isinstance(node, ast.Import) and any(alias.name == "pwd" for alias in node.names):
            found.append("%s:%d imports pwd" % (name, node.lineno))
        elif isinstance(node, ast.ImportFrom) and node.module == "pwd":
            found.append("%s:%d imports from pwd" % (name, node.lineno))
        elif isinstance(node, ast.ImportFrom) and node.module == "os" and any(a.name == "geteuid" for a in node.names):
            found.append("%s:%d imports geteuid from os" % (name, node.lineno))
        elif isinstance(node, ast.Attribute) and node.attr == "geteuid":
            found.append("%s:%d uses geteuid" % (name, node.lineno))
    return found


class OneModuleTest(unittest.TestCase):
    def test_no_other_module_reads_os_users_or_admin_rights_directly(self):
        found = []
        for name in sorted(os.listdir(SRC_KIT)):
            if name.endswith(".py") and name != "osusers.py":
                with open(os.path.join(SRC_KIT, name), encoding="utf-8") as handle:
                    found += banned_uses(handle.read(), name)
        self.assertEqual(found, [], "use kit.osusers (entry, home, name_of, is_admin) instead")

    def test_the_ban_sees_every_way_of_asking_directly(self):
        for source in ("import pwd", "import pwd as users", "from pwd import getpwnam", "from os import geteuid",
                       "from os import path, geteuid as euid", "import os\nos.geteuid()"):
            self.assertTrue(banned_uses(source), source)
        self.assertEqual(banned_uses("import os\nos.getcwd()\nfrom os import path"), [])


if __name__ == "__main__":
    unittest.main()
