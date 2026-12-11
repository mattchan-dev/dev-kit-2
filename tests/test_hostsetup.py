"""kit host setup: commands start from / (no getcwd noise under `sudo -u`), paths are absolute, and the plan repeats."""
import os
import shutil
import tempfile
import unittest

import harness  # puts src/ on the import path

from kit import hostsetup

USERS = {"runner": "kit-runner", "gatekeeper": "kit-gatekeeper", "reviewer": "kit-reviewer"}


class HostSetupTest(unittest.TestCase):
    def test_commands_run_from_root_even_when_started_in_an_unreadable_folder(self):
        work = tempfile.mkdtemp()
        out = os.path.join(work, "cwd.txt")
        locked = os.path.join(work, "locked")
        os.mkdir(locked)
        before = os.getcwd()
        try:
            os.chdir(locked)
            os.chmod(locked, 0o700)
            hostsetup.run_commands(hostsetup.Step("where", [["sh", "-c", "pwd > %s" % out]]))
        finally:
            os.chdir(before)
        with open(out) as handle:
            self.assertEqual(handle.read().strip(), "/")
        shutil.rmtree(work)

    def test_relative_pyz_becomes_absolute_and_the_plan_is_the_same_twice(self):
        here = os.getcwd()
        steps = hostsetup.plan("macos", "kit.pyz", USERS, ["org/app"], host_name="mac")
        first = hostsetup.render(steps, "macos", False)
        second = hostsetup.render(hostsetup.plan("macos", "kit.pyz", USERS, ["org/app"], host_name="mac"), "macos", False)
        self.assertEqual(first, second)
        self.assertIn("cp %s /usr/local/lib/kit/kit.pyz" % os.path.join(here, "kit.pyz"), first)
        self.assertIn("id -u kit-runner >/dev/null 2>&1 ||", first, "users are only made when missing")
        config = [st.files["/etc/kit/host.new"] for st in steps if "/etc/kit/host.new" in st.files][0]
        self.assertIn("app-key=/Users/kit-gatekeeper/.kit/gatekeeper-app.pem", config)


if __name__ == "__main__":
    unittest.main()
