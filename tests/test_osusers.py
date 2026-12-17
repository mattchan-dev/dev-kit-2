"""OS users come from one module: with KIT_FAKE_OS_USERS kit sees exactly the fake users and admin flag, whoever runs
the tests and whichever real users exist; and no other module asks the machine directly."""
import ast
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

    def test_without_the_fake_it_asks_the_machine(self):
        env = {k: v for k, v in os.environ.items() if k != osusers.FAKE_ENV}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(osusers.is_admin(), os.geteuid() == 0)
            self.assertIsNone(osusers.entry("kit-no-such-user-zz"))


class OneModuleTest(unittest.TestCase):
    def test_no_other_module_reads_os_users_or_admin_rights_directly(self):
        found = []
        for name in sorted(os.listdir(SRC_KIT)):
            if not name.endswith(".py") or name == "osusers.py":
                continue
            with open(os.path.join(SRC_KIT, name), encoding="utf-8") as handle:
                tree = ast.parse(handle.read(), name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import) and any(alias.name == "pwd" for alias in node.names):
                    found.append("%s:%d imports pwd" % (name, node.lineno))
                elif isinstance(node, ast.ImportFrom) and node.module == "pwd":
                    found.append("%s:%d imports from pwd" % (name, node.lineno))
                elif isinstance(node, ast.Attribute) and node.attr == "geteuid":
                    found.append("%s:%d uses geteuid" % (name, node.lineno))
        self.assertEqual(found, [], "use kit.osusers (entry, home, name_of, is_admin) instead")


if __name__ == "__main__":
    unittest.main()
