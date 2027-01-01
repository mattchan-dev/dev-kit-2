"""Run the real release command against fake GitHub and disposable host fixtures."""
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_enrollment
import test_one_release


if __name__ == "__main__":
    folder = Path(os.environ["KIT_EVIDENCE_DIR"])
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "one-release.log").open("w") as log:
        suite = unittest.defaultTestLoader.loadTestsFromModule(test_one_release)
        test_enrollment.EnrollmentTest.journey_path = folder / "journey.txt"
        suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(test_enrollment))
        result = unittest.TextTestRunner(stream=log, verbosity=2).run(suite)
        if not result.wasSuccessful() or result.skipped:
            raise SystemExit("release simulation failed or skipped a case")
        print("PASS: sixth project, separate release approval, certified pin and host recovery (%d cases)" % result.testsRun)
