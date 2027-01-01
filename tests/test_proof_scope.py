"""A PR runs and shows only the feature proofs it touches (its row is new or changed, or its proof script changed); the
nightly and release runs drive every feature and count toward graduation."""
import json
import os
import random
import tempfile
import unittest

from harness import DEFAULT_MARKS, SandboxTest, git
from test_proofs import FEATURES, FILES, comment

from kit import errors, preflight, proofcmd, proofs
from kit.settings import Settings, parse_rows

BASE = 'feature "greets the user"  proof="sh tests/proofs/greet.sh"  required=yes  suite=app\nfeature "shows the about page"  proof="sh ./tests/proofs/about.sh"\n'


class TouchedFeaturesTest(unittest.TestCase):
    def test_proofs_cannot_share_an_evidence_folder(self):
        rows = BASE + 'feature "greets-the-user" proof="true"\n'
        with tempfile.TemporaryDirectory() as root:
            self.assertIn("share an evidence folder", " ".join(proofs.problems(Settings(parse_rows(rows), []), root)))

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

    def test_helpers_in_subfolders_count_and_a_removed_rows_script_does_not(self):
        self.assertEqual(proofs.touched_features(BASE, BASE, ["tests/proofs/lib/fakes.py"]),
                         {"greets the user": "a helper next to its proof changed",
                          "shows the about page": "a helper next to its proof changed"})
        removed = BASE + 'feature "old"  proof="sh tests/proofs/old.sh"\n'
        self.assertEqual(proofs.touched_features(removed, BASE, ["tests/proofs/old.sh"]), {})

    def test_a_proof_kept_straight_in_a_top_folder_has_no_helpers(self):
        row = 'feature "top"  proof="sh tests/top_proof.sh"\n'
        self.assertEqual(proofs.touched_features(row, row, ["tests/test_unrelated.py"]), {})
        self.assertEqual(proofs.touched_features(row, row, ["tests/top_proof.sh"]), {"top": "its proof changed"})

    def test_dash_m_on_a_package_names_its_main_file(self):
        row = 'feature "pkg"  proof="python3 -m tests.proofs.pkg"\n'
        self.assertEqual(proofs.touched_features(row, row, ["tests/proofs/pkg/__main__.py"]), {"pkg": "its proof changed"})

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


def marks_naming(*names):
    return [preflight.feature_mark(list(names)) if h == preflight.FEATURE_PROOF else DEFAULT_MARKS.get(h, "%s: applied" % h)
            for h, _ in preflight.HABITS if not h.startswith("Peer review")]


class NamedFeatureTest(unittest.TestCase):
    def test_the_feature_proof_mark_names_features_in_quotes(self):
        body = '- Feature proof with evidence: applied: feature "sign in", feature "pays the bill", feature "sign in"\n'
        self.assertEqual(preflight.named_features(body), ["sign in", "pays the bill"])
        self.assertEqual(preflight.named_features("- " + preflight.feature_mark(["a b"])), ["a b"])
        self.assertEqual(preflight.named_features('- Feature proof with evidence: skipped: feature "x" is not mine\n'), [])
        self.assertEqual(preflight.named_features('- Feature proof with evidence: skipped: pending: the Runner runs it (named: feature "x")\n'), ["x"])
        self.assertEqual(preflight.named_features("- Feature proof with evidence: applied: screenshots\n"), [])

    def test_an_applied_mark_that_names_nothing_fails_only_when_no_row_or_proof_is_touched(self):
        body = "- Feature proof with evidence: applied: screenshots\n"
        problem = preflight.unnamed_feature_proof(body, {})
        self.assertIn('kit pr --feature "name"', problem[0])
        self.assertEqual(preflight.unnamed_feature_proof(body, {"x": "its row changed"}), [])
        self.assertEqual(preflight.unnamed_feature_proof("- " + preflight.feature_mark(["x"]), {}), [])
        self.assertEqual(preflight.unnamed_feature_proof("- Feature proof with evidence: skipped: docs only\n", {}), [])

    def test_named_features_split_into_known_and_unknown(self):
        body = "- " + preflight.feature_mark(["greets the user", "flies"])
        self.assertEqual(proofs.named_in_pr(body, ["greets the user"]),
                         ({"greets the user": proofs.NAMED_WHY}, ["flies"]))


class HistoryTest(unittest.TestCase):
    def test_a_scheduled_run_counts_once_per_commit(self):
        from kit import runner
        state = {"proof_history": []}

        class Workspace(runner.Workspace):
            def __init__(self):
                pass

            def update_state(self, change):
                change(state)

        ws = Workspace()
        record = {"proofs": [{"feature": "greets the user", "ok": True}], "pr": None, "commit": "abc"}
        ws.record_proofs(record)
        ws.record_proofs(record)
        ws.record_proofs(dict(record, commit="def"))
        ws.record_proofs({"proofs": [{"feature": "greets the user", "ok": True}], "pr": 7})
        self.assertEqual([(h["pr"], h.get("commit")) for h in state["proof_history"]], [(None, "abc"), (None, "def"), (7, None)])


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

    def test_docs_and_test_edits_leave_the_unused_feature_proof_for_sign_off(self):
        sb = self.sb
        for branch, path in (("docs", "docs/guide.md"), ("tests", "tests/check_output.py")):
            with self.subTest(path=path):
                sb.branch(branch)
                sb.commit({path: "Updated guide\n" if branch == "docs" else "assert 2 + 2 == 4\n"}, "Update " + branch)
                number = sb.open_pr("Update " + branch)
                self.assertIn({"pr": number, "ok": True}, sb.poll()["checked"])
                self.assertIn("no feature proof ran", comment(sb, number, "<!-- kit:sign-off -->"))
                self.assertEqual(comment(sb, number, "<!-- kit:evidence -->"), "")
                sb.approve(number)
                self.assertIn(number, sb.poll()["merged"])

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

    def test_a_pr_that_names_the_feature_it_fixes_runs_its_proof(self):
        sb = self.sb
        sb.branch("fix-greeting")
        sb.commit({"app/main.py": "print('helo')\n"}, "Fix the greeting")
        number = sb.open_pr("Fix the greeting", marks=marks_naming("greets the user"))
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": False}], "the named feature's proof runs and fails")
        evidence = comment(sb, number, "<!-- kit:evidence -->")
        self.assertIn("**greets the user** (required): **FAILS**", evidence)
        self.assertNotIn("about page", evidence)

    def test_an_unknown_feature_name_fails_and_lists_the_valid_ones(self):
        sb = self.sb
        sb.branch("typo")
        sb.commit({"app/util.py": "X = 1\n"}, "Helper")
        number = sb.open_pr("Helper", marks=marks_naming("greet the user"))
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": False}])
        status = comment(sb, number, "<!-- kit:status -->")
        self.assertIn('the PR names feature "greet the user" in its Feature proof mark, but kit-settings has no feature', status)
        self.assertIn('"greets the user"', status)

    def test_an_agent_cannot_mark_the_feature_proof_applied_without_the_kit(self):
        sb = self.sb
        sb.branch("vague")
        sb.commit({"app/util.py": "X = 2\n"}, "Helper")
        marks = ["%s: applied: screenshots" % h if h == preflight.FEATURE_PROOF else "%s: applied" % h
                 for h, _ in preflight.HABITS if not h.startswith("Peer review")]
        number = sb.open_pr("Helper", marks=marks)
        body = sb.fake("x").get_pr("org/app", number)["body"]
        self.assertNotIn("Feature proof with evidence: applied", body, "main has feature rows, so the kit writes this line, not the agent")
        self.assertEqual(preflight.unnamed_feature_proof("- %s: applied: screenshots\n" % preflight.FEATURE_PROOF, {}) != [], True)

    def test_a_new_row_named_in_the_mark_does_not_turn_the_pr_red(self):
        sb = self.sb
        sb.branch("new-named")
        with open(os.path.join(sb.agent, "kit-settings")) as handle:
            settings = handle.read()
        glossary = FILES["docs/GLOSSARY.md"] + "- **pays the bill**: pays.\n"
        sb.commit({"kit-settings": settings + 'feature "pays the bill"  proof="true"\n', "docs/GLOSSARY.md": glossary}, "New feature row")
        number = sb.open_pr("New feature row", marks=marks_naming("pays the bill"))
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": True}])
        self.assertIn('feature "pays the bill": new in this PR', comment(sb, number, "<!-- kit:status -->"))

    def test_kit_pr_feature_refuses_when_the_named_proof_fails(self):
        sb = self.sb
        sb.branch("still-broken")
        sb.commit({"app/main.py": "print('helo')\n"}, "Try to fix the greeting")
        bad = sb.kit_run(["pr", "--summary", "Greeting", "--session", "test:s", "--feature", "greets the user"], sb.agent, "agent", check=False)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("does not work yet, so the PR was not updated", bad.stdout + bad.stderr)
        self.assertIn("expected hello", bad.stdout + bad.stderr)
        self.assertEqual(sb.fake("x").list_open_prs("org/app"), [])

    def test_kit_pr_feature_test_drives_and_names_the_feature(self):
        sb = self.sb
        sb.branch("about-fix")
        sb.commit({"app/about.txt": "about\n"}, "About text")
        out = sb.kit_run(["pr", "--summary", "About text", "--session", "test:s", "--feature", "shows the about page"], sb.agent, "agent").stdout
        number = int(out.split("PR #")[1].split()[0])
        body = sb.fake("x").get_pr("org/app", number)["body"]
        self.assertIn('Feature proof with evidence: applied: kit: feature "shows the about page" passed on this commit', body)
        self.assertEqual(preflight.named_features(body), ["shows the about page"])
        self.assertIn('feature "shows the about page": works', body)
        bad = sb.kit_run(["pr", "--summary", "About text", "--feature", "about page"], sb.agent, "agent", check=False)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn('no feature or property named "about page"', bad.stdout + bad.stderr)

    def test_a_row_main_changed_after_the_branch_point_is_not_this_branchs_change(self):
        sb = self.sb
        sb.branch("early")
        sb.commit({"app/util.py": "X = 3\n"}, "Early helper")
        sb.branch("row")
        with open(os.path.join(sb.agent, "kit-settings")) as handle:
            settings = handle.read()
        sb.commit({"kit-settings": settings.replace('proof="sh tests/proofs/about.sh"  suite=app', 'proof="sh tests/proofs/about.sh"  suite=app  runs=1')}, "Tune the about row")
        number = sb.open_pr("Tune the about row")
        sb.approve(number)
        self.assertIn(number, sb.poll().get("merged", []))
        git(["checkout", "-q", "early"], sb.agent)
        git(["fetch", "-q", "upstream"], sb.agent)
        out = sb.kit_run(["test-drive"], sb.agent, "agent").stdout
        self.assertNotIn("about page", out)
        self.assertIn("no feature this PR touches", out)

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
