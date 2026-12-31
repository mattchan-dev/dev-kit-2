"""Model rows: the `model` row kind, the Formal model mark it earns, the hotspots report counting it for state machines,
and the model check of the Runner's PR lifecycle (tests/models/pr_lifecycle.py), including that each invariant catches
the bug it is there for."""
import ast
import os
import sys
import tempfile
import unittest
from unittest import mock

from harness import ROOT

from kit import preflight, proofs, runner, sweep, tofix
from kit.settings import load_text

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "models"))

import pr_lifecycle

ROW = 'model  "orders lifecycle"  run="python3 tests/models/orders.py"\n'
ORDERS = 'def advance(order):\n    if order["status"] == "new":\n        order["status"] = "paid"\n    elif order["status"] == "paid":\n        order["status"] = "shipped"\n'


def kit_settings_text():
    with open(os.path.join(ROOT, "kit-settings")) as handle:
        return handle.read()


def small(**bounds):
    values = {"MAX_HEAD": 1, "MAX_MAIN": 1}
    values.update(bounds)
    return mock.patch.multiple(pr_lifecycle, **values)


class ModelRowTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.evidence = folder.name

    def test_review_gets_checked_marks_without_publishing_a_verdict_or_overwriting_the_pr(self):
        ws = mock.Mock()
        ws.show.return_value = None
        body = "Order processing\n\n## Preflight\n- Formal model for hard state machines: not used: kit: no model row ran\n"
        pr = dict(number=1, body=body)
        record = dict(tree="tree", base="base", pr_head="head", ok=True,
                      proofs=[dict(kind="model", feature="orders lifecycle", ok=True)])
        evidence = runner.marks.Evidence()
        evidence.reviewer_rows = 1
        with mock.patch.object(runner.marks, "from_git", return_value=evidence):
            packet = runner.body_with_marks(ws, pr, record, load_text(ROW))
        self.assertIn("model row ran on this commit: orders lifecycle", packet)
        self.assertNotIn("no model row ran", packet)
        self.assertIn("Peer review (fresh session): pending:", packet)
        self.assertNotIn("skipped: pending:", packet)
        self.assertEqual(pr["body"], body)
        ws.gh.update_pr.assert_not_called()

    def test_a_model_row_runs_like_a_property_row_without_a_seed(self):
        settings = load_text(ROW)
        found = proofs.all_proofs(settings)
        self.assertEqual([(p.kind, p.name, p.command) for p in found], [("model", "orders lifecycle", "python3 tests/models/orders.py")])
        results = proofs.run_all(settings, lambda command, label: (0, "3 states"), self.evidence, [], seed=7)
        self.assertEqual((results[0]["kind"], results[0]["ok"], "seed" in results[0]), ("model", True, False))
        self.assertEqual(proofs.verdict_lines(results), ['model "orders lifecycle": works [advisory]'])

    def test_a_new_or_changed_model_row_is_touched(self):
        self.assertEqual(proofs.touched_features("", ROW, []), {"orders lifecycle": "new in this PR"})
        self.assertEqual(proofs.touched_features(ROW, ROW, ["tests/models/orders.py"]), {"orders lifecycle": "its proof changed"})

    def test_a_model_row_runs_when_the_code_it_models_changes(self):
        row = ROW.rstrip("\n") + "  covers=app/orders.py,app/billing.py\n"
        self.assertEqual(proofs.touched_features(row, row, ["app/billing.py"]), {"orders lifecycle": proofs.MODELLED_WHY})
        self.assertEqual(proofs.touched_features(row, row, ["app/other.py"]), {})
        feature = 'feature  "orders"  proof="python3 tests/proofs/orders.py"  covers=app/orders.py\n'
        self.assertEqual(proofs.touched_features(feature, feature, ["app/orders.py"]), {})

    def test_covers_must_name_real_files_on_a_model_row_only(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "app"))
            with open(os.path.join(root, "app", "orders.py"), "w") as handle:
                handle.write(ORDERS)
            good = load_text(ROW.rstrip("\n") + "  covers=app/orders.py\n")
            self.assertEqual(proofs.problems(good, root), [])
            missing = load_text(ROW.rstrip("\n") + "  covers=app/gone.py\n")
            self.assertEqual(len(proofs.problems(missing, root)), 1)
            self.assertIn("covers app/gone.py, which does not exist", proofs.problems(missing, root)[0])
            on_property = load_text('property  "orders"  run="python3 tests/props/orders.py"  covers=app/orders.py\n')
            self.assertIn("covers= is only for model rows", proofs.problems(on_property, root)[0])

    def test_the_lifecycle_row_covers_the_kit_modules_the_model_imports_and_the_pr_states(self):
        row = [r for r in load_text(kit_settings_text()).of("model") if r.name == "runner pr lifecycle"][0]
        with open(os.path.join(ROOT, "tests", "models", "pr_lifecycle.py")) as handle:
            tree = ast.parse(handle.read())
        imported = {"src/kit/%s.py" % alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                    and node.module == "kit" for alias in node.names}
        self.assertEqual(imported, {"src/kit/preflight.py", "src/kit/runner.py", "src/kit/tofix.py"})
        self.assertEqual(set(row.list_opt("covers")), imported | {"src/kit/github.py", "src/kit/review.py"})
        self.assertEqual(proofs.touched_features(kit_settings_text(), kit_settings_text(), ["./src/kit/github.py"]),
                         {"runner pr lifecycle": proofs.MODELLED_WHY})

    def test_a_formal_model_skip_reaches_the_sign_off_box_again(self):
        body = "- Formal model for hard state machines: skipped: no time"
        self.assertEqual(preflight.sign_off_items(body, [name for name, _ in preflight.HABITS], [], []),
                         [("skip", "Formal model for hard state machines: skipped: no time")])


class HotspotsCountModelRowsTest(unittest.TestCase):
    def entry(self):
        return {"kind": "state machine", "path": "app/orders.py", "line": 2, "names": ["status"], "why": "moves",
                "values": ["new", "paid", "shipped"]}

    def test_a_state_machine_names_its_model_row_and_a_parser_never_counts_one(self):
        text = 'from app import orders\nfor s in ("new", "paid"):\n    orders.advance({"status": s})\n'
        with mock.patch.object(sweep, "row_texts", return_value=[("model", "orders lifecycle", text, [])]), \
                mock.patch.object(sweep, "code_files", return_value=["app/orders.py"]), \
                mock.patch.object(sweep, "read", return_value=ORDERS + "\ndef parse_order(t):\n    return orders\n"):
            report = sweep.find("/nowhere", load_text(""))
        machine = report["state_machines"][0]
        self.assertEqual(machine["covered_by"], ["model: orders lifecycle"])
        self.assertEqual(sweep.coverage(machine), "model: orders lifecycle")
        self.assertEqual([p["covered_by"] for p in report["parsers"]], [[]])
        self.assertIn("1 state machines (0 without a model row)", sweep.summary(report))

    def test_covers_decides_which_state_machines_a_model_row_covers(self):
        text = 'from app import orders\nfor s in ("new", "paid"):\n    orders.advance({"status": s})\n'
        self.assertTrue(sweep.row_covers(self.entry(), "model", "", ["app/orders.py"]))
        self.assertFalse(sweep.row_covers(self.entry(), "model", text, ["app/billing.py"]))
        self.assertTrue(sweep.row_covers(self.entry(), "model", text, []))
        parser = dict(self.entry(), kind="parser")
        self.assertFalse(sweep.row_covers(parser, "model", text, ["app/orders.py"]))

    def test_a_property_row_alone_still_says_no_model_row(self):
        item = dict(self.entry(), covered_by=["property: orders round trip"])
        self.assertEqual(sweep.coverage(item), "property: orders round trip; no model row")

    def test_the_kit_s_pr_state_machine_has_the_lifecycle_model(self):
        with open(os.path.join(ROOT, "kit-settings"), encoding="utf-8") as handle:
            report = sweep.find(ROOT, load_text(handle.read()))
        github = [m for m in report["state_machines"] if m["path"] == "src/kit/github.py"]
        self.assertEqual([m["covered_by"] for m in github], [["model: runner pr lifecycle"]])


class LifecycleModelTest(unittest.TestCase):
    def test_both_mergers_wait_for_review_and_recheck_the_pair_under_the_lock(self):
        def step(state, name):
            return dict(pr_lifecycle.steps(state, False))[name]
        approved = step(pr_lifecycle.START, "Owner approves")
        pending = step(approved, "poll: pass saved before review")
        ready = step(pending, "poll: review finishes")
        for job in ("poll", "merge-ready"):
            self.assertEqual(step(step(pending, job + ": lock"), job + ": release"), pending)
            locked = step(ready, job + ": lock")
            self.assertFalse(any(name.endswith(": lock") for name, _ in pr_lifecycle.steps(locked, False)))
            self.assertTrue(step(locked, job + ": merge").merged)
            for movement in ("push", "main moves"):
                self.assertFalse(step(step(locked, movement), job + ": release").merged)

    def test_every_invariant_holds_on_the_kit_as_it_is(self):
        with small():
            result = pr_lifecycle.explore()
        self.assertEqual(result["broken"], [], result["trace"])
        self.assertGreater(result["states"], 100)

    def test_the_dec_18_list_breaks_carry_in_three_steps(self):
        with small():
            result = pr_lifecycle.explore(old_carry=True)
        self.assertEqual((result["broken"], result["trace"]),
                         (["carry"], ["poll: check passes, review blocker", "push", "poll: check fails"]))

    def test_a_gate_without_the_approval_check_breaks_approval(self):
        with small(), mock.patch.object(runner, "owner_approved", return_value=True):
            self.assertIn("approval", pr_lifecycle.explore()["broken"])

    def test_a_gate_that_ignores_blockers_breaks_cleared(self):
        with small(), mock.patch.object(tofix, "merge_blockers", return_value=[]):
            self.assertEqual(pr_lifecycle.explore()["broken"], ["cleared"])

    def test_a_gate_that_ignores_the_certificate_breaks_certified(self):
        with small(), mock.patch.object(pr_lifecycle, "verdict", side_effect=lambda state: True):
            self.assertIn("certified", pr_lifecycle.explore()["broken"])

    def test_a_runner_that_polled_merged_prs_would_merge_twice(self):
        with small(), mock.patch.object(pr_lifecycle, "POLLS_OPEN_PRS_ONLY", False):
            self.assertEqual(pr_lifecycle.explore()["broken"], ["once"])

    def test_notes_owed_on_every_head_break_tidy_once_right_after_the_tidy_up_round(self):
        with small(), mock.patch.object(tofix, "spare_reason", return_value=""):
            result = pr_lifecycle.explore()
        self.assertEqual((result["broken"], result["trace"]), (["tidy-once"], ["poll: check passes, review note", "push"]))

    def test_dropping_old_reviews_never_changes_the_list(self):
        state = pr_lifecycle.START
        with small(MAX_HEAD=3):
            self.walk(state)

    def walk(self, state):
        for step in ["poll: check passes, review blocker", "push", "poll: check passes, review should-fix", "push",
                     "poll: check passes, review blocker", "push", "main moves", "poll: check fails"]:
            state = dict(pr_lifecycle.steps(state, False))[step]
            for old_carry in (False, True):
                self.assertEqual(pr_lifecycle.fix_state(state, old_carry), pr_lifecycle.fix_state(pr_lifecycle.normal(state), old_carry), step)
        self.assertEqual(len(state.reviews), 3, "three reviews, so normal() dropped one")

    def test_the_row_prints_its_result_and_writes_the_log(self):
        with tempfile.TemporaryDirectory() as folder:
            with small(), mock.patch.dict(os.environ, {"KIT_EVIDENCE_DIR": folder}), mock.patch("sys.stdout"):
                self.assertEqual(pr_lifecycle.main([]), 0)
                self.assertEqual(pr_lifecycle.main(["--old-carry"]), 1)
            with open(os.path.join(folder, "pr-lifecycle.log"), encoding="utf-8") as handle:
                self.assertIn("BROKEN: carry", handle.read())


if __name__ == "__main__":
    unittest.main()
