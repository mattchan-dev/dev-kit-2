"""Habit 2's fix proof: the Runner runs the PR's changed test files on main and on the PR; one that fails on main and
passes on the PR proves the correction is covered."""
import os
import unittest

from harness import Sandbox

from kit import fixproof, marks, preflight
from kit.settings import load_text

ROW = 'fix-proof  checks  run="sh {file}"  files=tests/check_*.sh\n'
MARKS = ["Clean up old patterns: applied: none", "Ban what is easy to misuse: applied: n/a", "Script the chore: applied: n/a",
         "Feature proof with evidence: skipped: no feature", "Plan and design first: applied: tiny fix, no plan needed",
         "Every correction becomes a check: applied: I promise", "No comments: applied: none"]


def evidence(**values):
    found = marks.Evidence()
    for key, value in values.items():
        setattr(found, key, value)
    return found


class FixProofRulesTest(unittest.TestCase):
    def test_rows_files_and_commands(self):
        row = fixproof.row_of(load_text(ROW))
        self.assertEqual(fixproof.test_files(row, ["tests/check_a.sh", "app/x.py", "tests/check_gone.sh"],
                                             lambda p: p != "tests/check_gone.sh"), ["tests/check_a.sh"])
        self.assertEqual(fixproof.command(row, "tests/check a.sh"), "sh 'tests/check a.sh'")
        self.assertEqual(len(fixproof.settings_problems(load_text("fix-proof x run=\"sh\"\n"))), 2)

    def test_proven_only_when_it_fails_on_main_and_passes_on_the_pr(self):
        found = fixproof.result(["a", "b", "c"], {"a": 1, "b": 0, "c": 1}, {"a": 0, "b": 0, "c": 1})
        self.assertEqual(found["proven"], ["a"])

    def test_the_mark(self):
        self.assertIsNone(marks.correction_mark(evidence()), "no fix-proof row: the agent's judgment")
        self.assertEqual(marks.correction_mark(evidence(fix_proof_row=True))[0], "not used")
        self.assertTrue(marks.correction_mark(evidence(fix_proof_row=True, test_files=["t"]))[1].startswith("pending: "))
        self.assertEqual(marks.correction_mark(evidence(fix_proof_row=True, fix_proof=fixproof.result(["t"], {"t": 1}, {"t": 0}))),
                         ("applied", "kit: t fails (or cannot run) on main and passes on this PR"))
        self.assertEqual(marks.correction_mark(evidence(fix_proof_row=True, fix_proof=fixproof.result(["t"], {"t": 0}, {"t": 0}))),
                         ("not used", "kit: no changed test fails on main (1 ran)"))

    def test_code_changed_without_a_test_that_fails_on_main_is_a_skip(self):
        code = {"fix_proof_row": True, "code_changed": ["app/x.py"]}
        self.assertEqual(marks.correction_mark(evidence(**code)), ("skipped", "kit: code changed (app/x.py) but no test file changed"))
        self.assertEqual(marks.correction_mark(evidence(fix_proof=fixproof.result(["t"], {"t": 0}, {"t": 0}), **code)),
                         ("skipped", "kit: no changed test fails on main (1 ran)"))

    def test_a_proof_that_could_not_run_is_a_skip_with_its_reason(self):
        self.assertEqual(marks.correction_mark(evidence(fix_proof_row=True, fix_proof=fixproof.failed("ls-tree said no"))),
                         ("skipped", "kit: the fix proof could not run: ls-tree said no"))

    def test_tests_beside_the_code_bring_no_product_code_onto_main(self):
        row = fixproof.row_of(load_text('fix-proof js run="npx jest {file}" files=src/**/*.test.ts,src/kit/tests/test_*.py\n'))
        self.assertEqual(fixproof.test_folders(row), ["src/kit/tests/"])
        changed = ["src/app/cart.ts", "src/app/cart.test.ts", "src/kit/tests/helpers.py", "src/kit/core.py"]
        self.assertEqual(fixproof.overlay_files(row, changed, lambda p: True), ["src/app/cart.test.ts", "src/kit/tests/helpers.py"])

    def test_changed_helpers_under_the_test_folder_go_on_main_too(self):
        row = fixproof.row_of(load_text(ROW))
        changed = ["tests/check_a.sh", "tests/helpers.sh", "app/x.py", "tests/gone.sh"]
        self.assertEqual(fixproof.overlay_files(row, changed, lambda p: p != "tests/gone.sh"), ["tests/check_a.sh", "tests/helpers.sh"])


class FixProofRunnerTest(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox(extra_settings=ROW, extra_files={"tests/check_hello.sh": "python3 app/main.py | grep -q hello\n"})

    def tearDown(self):
        if not os.environ.get("KIT_KEEP_SANDBOX"):
            self.sb.cleanup()

    def mark(self, number):
        body = self.sb.fake("x").get_pr("org/app", number)["body"]
        return preflight.parse_marks(body)[marks.CORRECTION]

    def test_a_new_test_that_fails_on_main_proves_the_fix(self):
        sb = self.sb
        sb.branch("fix")
        sb.commit({"app/main.py": "print('hi')\n", "tests/check_hello.sh": "python3 app/main.py | grep -q hi\n"}, "Say hi")
        number = sb.open_pr("Say hi", marks=MARKS)
        self.assertTrue(self.mark(number)[1].startswith("pending: "), "the agent cannot claim it")
        result = sb.poll()
        self.assertEqual(result["checked"], [{"pr": number, "ok": True}], result)
        self.assertEqual(self.mark(number), ("applied", "kit: tests/check_hello.sh fails (or cannot run) on main and passes on this PR"))

    def test_a_test_that_already_passes_on_main_proves_nothing(self):
        sb = self.sb
        sb.branch("tidy")
        sb.commit({"tests/check_hello.sh": "python3 app/main.py | grep -q hel\n"}, "Loosen the check")
        number = sb.open_pr("Loosen the check", marks=MARKS)
        sb.poll()
        self.assertEqual(self.mark(number), ("not used", "kit: no changed test fails on main (1 ran)"))

    def test_a_new_helper_goes_on_main_so_a_missing_import_proves_nothing(self):
        sb = self.sb
        sb.branch("helper")
        sb.commit({"tests/greeting.sh": "WANT=hello\n", "tests/check_greeting.sh": ". tests/greeting.sh && python3 app/main.py | grep -q $WANT\n"},
                  "Add a greeting check with a helper")
        number = sb.open_pr("Add a greeting check with a helper", marks=MARKS)
        sb.poll()
        self.assertEqual(self.mark(number), ("not used", "kit: no changed test fails on main (1 ran)"))


if __name__ == "__main__":
    unittest.main()
