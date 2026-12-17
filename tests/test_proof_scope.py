"""A PR runs and shows only the feature proofs it touches (its row is new or changed, or its proof script changed); the
nightly and release runs drive every feature and count toward graduation."""
import json
import os
import random
import tempfile
import unittest

from harness import SandboxTest, git
from test_proofs import FEATURES, FILES, comment

from kit import errors, proofcmd, proofs
from kit.settings import Settings, parse_rows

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

    def test_paths_are_matched_by_their_normal_form_not_by_stripping_dots(self):
        row = 'feature "hidden"  proof="sh .hidden/x.sh"\nfeature "up"  proof="sh ../tests/proofs/up.sh"\n'
        self.assertEqual(proofs.touched_features(row, row, [".hidden/x.sh"]), {"hidden": "its proof changed"})
        self.assertEqual(proofs.touched_features(row, row, ["hidden/x.sh", "tests/proofs/up.sh"]), {})
        twice = 'feature "x"  proof="python3 ./tests/./proofs/x.py --fast"\n'
        self.assertEqual(proofs.touched_features(twice, twice, ["tests/proofs/x.py"]), {"x": "its proof changed"})

    def test_a_module_run_with_dash_m_names_its_file(self):
        row = 'feature "m"  proof="python3 -m tests.proofs.m_proof"\n'
        self.assertEqual(proofs.touched_features(row, row, ["tests/proofs/m_proof.py"]), {"m": "its proof changed"})

    def test_a_helper_next_to_a_proof_touches_it_but_a_sibling_proof_does_not(self):
        self.assertEqual(proofs.touched_features(BASE, BASE, ["tests/proofs/fakes.py"]),
                         {"greets the user": "a helper next to its proof changed",
                          "shows the about page": "a helper next to its proof changed"})
        self.assertEqual(proofs.touched_features(BASE, BASE, ["tests/proofs/greet.sh"]), {"greets the user": "its proof changed"})

    def test_a_property_row_is_touched_by_its_run_command_and_named_as_a_property(self):
        row = 'property "sorts"  run="python3 tests/props/sorts.py"\n'
        self.assertEqual(proofs.touched_features(row, row, ["tests/props/sorts.py"]), {"sorts": "its proof changed"})
        self.assertEqual(proofs.scope_lines({"sorts": "new in this PR"}, [], {"sorts": "property"}),
                         ['property "sorts": new in this PR, so not on the target yet; shown in the author\'s evidence'])

    def test_an_empty_only_list_runs_no_proof(self):
        settings = Settings(parse_rows(FEATURES, "kit-settings"), [])
        ran = []
        self.assertEqual(proofs.run_all(settings, lambda line, label: ran.append(label) or (0, ""), tempfile.mkdtemp(), [], only=[]), [])
        self.assertEqual(ran, [])

    def test_test_drive_without_kit_settings_is_a_kit_error(self):
        with tempfile.TemporaryDirectory() as root:
            with self.assertRaises(errors.KitError):
                proofcmd.touched_here(root, "main")

    def test_scope_lines_name_new_rows_and_say_when_nothing_is_touched(self):
        self.assertEqual(proofs.scope_lines({"pays the bill": "new in this PR"}, []),
                         ['feature "pays the bill": new in this PR, so not on the target yet; shown in the author\'s evidence'])
        self.assertIn("no feature this PR touches", proofs.scope_lines({}, [])[0])
        self.assertEqual(proofs.scope_lines({"greets the user": "its proof changed"}, ["greets the user"]), [])


class PathFormPropertyTest(unittest.TestCase):
    """Any spelling of a proof's path inside the repo matches the changed file; nothing outside its folder does."""

    def test_spellings_of_a_proof_path(self):
        rand = random.Random(34)
        for _ in range(300):
            parts = [rand.choice(["a", "b", "proofs", "x-y", ".dot"]) for _ in range(rand.randint(1, 3))]
            path = "/".join(parts + ["p%d.sh" % rand.randint(0, 9)])
            spelled = "/".join(rand.choice(["", "./"]) + part for part in path.split("/"))
            row = 'feature "f"  proof="sh %s --flag"\n' % spelled
            self.assertEqual(proofs.touched_features(row, row, [path]), {"f": "its proof changed"}, spelled)
            elsewhere = "other/" + path
            self.assertEqual(proofs.touched_features(row, row, [elsewhere]), {}, (spelled, elsewhere))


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
        sb.approve(number)
        self.assertIn(number, sb.poll().get("merged", []))
        out = sb.kit_run(["runner", "nightly", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]").stdout
        nightly = json.loads([l for l in out.splitlines() if l.startswith("{")][-1])
        self.assertIn("FAILED", nightly["line"], "the nightly run drives every feature and catches the broken greeting")
        with open(os.path.join(sb.dir, "hosts", "wsl-a", "state", "org_app", "state.json")) as handle:
            history = json.load(handle)["proof_history"]
        self.assertIn({"feature": "greets the user", "ok": False, "pr": None},
                      [{k: h.get(k) for k in ("feature", "ok", "pr")} for h in history], "the nightly run's results are recorded")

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
