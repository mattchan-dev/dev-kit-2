import unittest
from pathlib import Path


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


class KitCiWorkflowsTest(unittest.TestCase):
    def test_hosted_mac_is_manual_only(self):
        manual = (WORKFLOWS / "kit-macos.yml").read_text(encoding="utf-8")
        self.assertIn("\non: [workflow_dispatch]\n", manual)
        self.assertIn("runs-on: macos-", manual)
        self.assertIn("cd tests && python3 run_tests.py", manual)

    def test_prs_and_main_run_the_suite_on_linux_without_a_hosted_mac(self):
        automatic = (WORKFLOWS / "kit-ci.yml").read_text(encoding="utf-8")
        self.assertIn("pull_request:", automatic)
        self.assertIn("push:\n    branches: [main]", automatic)
        self.assertIn("runs-on: ubuntu-", automatic)
        self.assertIn("cd tests && python3 run_tests.py", automatic)
        self.assertNotIn("runs-on: macos-", automatic)
