"""A PR runs and shows only the feature proofs it touches (its row is new or changed, or its proof script changed); the
nightly and release runs drive every feature and count toward graduation."""
import json
import os
import unittest

from harness import SandboxTest, git
from test_proofs import FEATURES, FILES, comment

from kit import proofs

BASE = 'feature "greets the user"  proof="sh tests/proofs/greet.sh"  required=yes  suite=app\nfeature "shows the about page"  proof="sh ./tests/proofs/about.sh"\n'


class TouchedFeaturesTest(unittest.TestCase):
    def test_a_new_row_a_changed_row_and_a_changed_proof_are_touched(self):
        head = BASE.replace("suite=app", "suite=app  needs=macos") + 'feature "pays the bill"  proof="true"\n'
        self.assertEqual(proofs.touched_features(BASE, head, ["tests/proofs/about.sh"]),
                         {"greets the user": "its row changed", "shows the about page": "its proof changed",
                          "pays the bill": "new in this PR"})

    def test_code_and_other_files_touch_nothing(self):
        self.assertEqual(proofs.touched_features(BASE, BASE, ["app/main.py", "tests/run.sh", "README.md"]), {})

    def test_a_removed_row_is_not_touched(self):
        self.assertEqual(proofs.touched_features(BASE, BASE.split("\n")[0] + "\n", []), {})

    def test_scope_lines_name_new_rows_and_say_when_nothing_is_touched(self):
        self.assertEqual(proofs.scope_lines({"pays the bill": "new in this PR"}, []),
                         ['feature "pays the bill": new in this PR, so not on the target yet; shown in the author\'s evidence'])
        self.assertIn("no feature this PR touches", proofs.scope_lines({}, [])[0])
        self.assertEqual(proofs.scope_lines({"greets the user": "its proof changed"}, ["greets the user"]), [])


class ProofScopeTest(SandboxTest):
    extra_settings = FEATURES
    extra_files = FILES

    def test_an_untouched_required_feature_does_not_run_on_a_pr(self):
        sb = self.sb
        sb.branch("untouched")
        sb.commit({"app/main.py": "print('helo')\n"}, "Break the greeting without touching its proof")
        number = sb.open_pr("Break the greeting")
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": True}], "the release run, not the PR, catches it")
        status = comment(sb, number, "<!-- kit:status -->")
        self.assertIn("no feature this PR touches", status)
        self.assertEqual(comment(sb, number, "<!-- kit:evidence -->"), "", "no evidence comment without a touched feature")

    def test_only_the_touched_feature_runs_and_shows(self):
        sb = self.sb
        sb.branch("about")
        sb.commit({"app/about.txt": "about\n", "tests/proofs/about.sh": FILES["tests/proofs/about.sh"] + "true\n"}, "About page")
        number = sb.open_pr("About page")
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": True}])
        evidence = comment(sb, number, "<!-- kit:evidence -->")
        self.assertIn("**shows the about page**", evidence)
        self.assertNotIn("greets the user", evidence)
        self.assertNotIn("retries the upload", evidence)

    def test_a_row_new_in_the_pr_is_named_not_run(self):
        sb = self.sb
        sb.branch("new-row")
        with open(os.path.join(sb.agent, "kit-settings")) as handle:
            settings = handle.read()
        glossary = FILES["docs/GLOSSARY.md"] + "- **pays the bill**: pays.\n"
        sb.commit({"kit-settings": settings + 'feature "pays the bill"  proof="true"\n', "docs/GLOSSARY.md": glossary}, "New feature row")
        number = sb.open_pr("New feature row")
        sb.poll()
        status = comment(sb, number, "<!-- kit:status -->")
        self.assertIn('feature "pays the bill": new in this PR, so not on the target yet; shown in the author\'s evidence', status)
        self.assertNotIn("greets the user", status)

    def test_test_drive_runs_only_touched_features_unless_all(self):
        sb = self.sb
        sb.branch("drive")
        sb.commit({"tests/proofs/greet.sh": FILES["tests/proofs/greet.sh"] + "true\n"}, "Touch the greeting proof")
        out = sb.kit_run(["test-drive"], sb.agent, "agent").stdout
        self.assertIn('feature "greets the user": works', out)
        self.assertNotIn("about page", out)
        every = sb.kit_run(["test-drive", "--all"], sb.agent, "agent", check=False).stdout
        self.assertIn("about page", every)

    def test_the_release_run_drives_every_feature_and_counts_toward_graduation(self):
        sb = self.sb
        out = sb.kit_run(["runner", "release-run", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]").stdout
        release = json.loads([l for l in out.splitlines() if l.startswith("{")][-1])
        self.assertIn("of 4 features work", release["line"])
        with open(os.path.join(sb.dir, "hosts", "wsl-a", "state", "org_app", "state.json")) as handle:
            history = json.load(handle)["proof_history"]
        self.assertEqual(sorted({h["feature"] for h in history}),
                         ["greets the user", "main runs for any seed", "retries the upload", "shows the about page"])
        self.assertTrue(all(h["pr"] is None for h in history))


if __name__ == "__main__":
    unittest.main()
