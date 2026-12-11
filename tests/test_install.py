"""`kit install` on an existing repo leaves a branch whose quick check passes (found by installing on dev-kit-2 itself)."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from harness import git, pyz


class InstallTest(unittest.TestCase):
    def test_install_on_an_existing_repo_passes_its_own_quick_check(self):
        root = tempfile.mkdtemp(prefix="kit-install-")
        try:
            main = os.path.join(root, "main")
            os.makedirs(os.path.join(main, "src"))
            os.makedirs(os.path.join(main, ".gemini"))
            for path, text in (("src/app.py", "print('hi')\n"), ("README.md", "# app\n"), (".gemini/notes.txt", "x\n")):
                with open(os.path.join(main, path), "w") as handle:
                    handle.write(text)
            git(["init", "-q", "-b", "main"], main)
            git(["add", "-A"], main)
            git(["commit", "-qm", "start"], main)
            wt = os.path.join(root, "wt")
            git(["worktree", "add", "-q", wt, "-b", "work"], main)
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
                       GIT_COMMITTER_EMAIL="t@example.invalid")
            kit = pyz()
            done = subprocess.run([sys.executable, kit, "install", "--owner", "o", "--agent", "a", "--pyz", kit],
                                  cwd=wt, env=env, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            check = subprocess.run([sys.executable, "kit.pyz", "check", "--level", "quick-check", "--base", "main"],
                                   cwd=wt, env=env, capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
            self.assertIn("ok   docs", check.stdout, "each check reports under its own name")
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
