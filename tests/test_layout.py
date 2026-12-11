"""iOS layout rules (`kit ios layout`): the ported 1.x cases all pass."""
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


class LayoutTest(unittest.TestCase):
    def test_ported_layout_cases_pass(self):
        done = subprocess.run([sys.executable, os.path.join(HERE, "layout_cases.py")], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("PASS", done.stdout)


if __name__ == "__main__":
    unittest.main()
