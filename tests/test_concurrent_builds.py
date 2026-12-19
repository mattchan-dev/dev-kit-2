"""Test workers build the same kit.pyz at once: on Linux the pool forks, so every worker shares harness.BUILD_DIR."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import harness

BUILD = os.path.join(harness.ROOT, "scripts", "build_pyz.py")
BUILDERS = 12


class ConcurrentBuildTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_many_builds_of_one_output_at_once_all_succeed_with_the_same_bytes(self):
        out = os.path.join(self.dir, "release-1", "kit.pyz")
        procs = [subprocess.Popen([sys.executable, BUILD, "--version", "release-1", "--out", out],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(BUILDERS)]
        results = [(p.wait(), p.stderr.read(), p.stdout.read().strip()) for p in procs]
        for proc in procs:
            proc.stdout.close()
            proc.stderr.close()
        self.assertEqual([code for code, _, _ in results], [0] * BUILDERS, [err for _, err, _ in results if err][:1])
        self.assertEqual(len({digest for _, _, digest in results}), 1, "a reproducible build gives one checksum")
        self.assertEqual(sorted(os.listdir(os.path.dirname(out))), ["kit.pyz"], "no temp file is left behind")


if __name__ == "__main__":
    unittest.main()
