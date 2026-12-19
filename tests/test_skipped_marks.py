"""The always-skipped habits: the hotspots sweep, the verify driver, the property rows, a failed check that keeps the
review items (seen live on Dec 18), marks read only from the preflight section, and a habit no row can serve never
reaching the sign-off box (seen as skipped on old habit lists)."""
import contextlib
import importlib
import io
import os
import random
import subprocess
import sys
import unittest
from unittest import mock

from harness import ROOT

from kit import marks, preflight, sweep, tofix
from kit.settings import load_text

TESTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(TESTS, "props"))
OLD_HABITS = ["Design first", "Every correction becomes a check", "Feature proof with evidence", "Peer review (fresh session)",
              "Doors", "No comments", "Clean up old patterns", "Property tests where useful",
              "Formal model for hard state machines", "Reusable verify driver", "Ban what is easy to misuse",
              "Keep written rules thin", "Plan first", "Script the chore"]
NEW_HABITS = [name for name, _ in preflight.HABITS]
ORDERS = '''import json

STATUS_LINE = "status: %s"


def parse_order(text):
    return json.loads(text)


def render_status(order):
    return STATUS_LINE % order["status"]


def read_status(line):
    return line[8:]


def advance(order):
    if order["status"] == "new":
        order["status"] = "paid"
    elif order["status"] == "paid":
        order["status"] = "shipped"
'''


class MarksOnlyInTheSectionTest(unittest.TestCase):
    def body(self, before: str) -> str:
        section = preflight.template(NEW_HABITS, {preflight.norm(h): ("applied", "") for h in NEW_HABITS})
        return "Summary\n\n" + before + "\n\n" + section + "\n"

    def test_a_pasted_or_fenced_skip_adds_no_mark_and_no_sign_off_line(self):
        for pasted in ("- Script the chore: skipped: pasted from the old PR",
                       "```\n## Preflight\n\n- Script the chore: skipped: in a log\n```",
                       "> - Script the chore: waived: quoted",
                       "~~~\n## Preflight\n\n- Script the chore: skipped: in a tilde fence\n~~~",
                       "```\n~~~\n## Preflight\n- Script the chore: skipped: a tilde line inside backticks\n```"):
            body = self.body(pasted)
            self.assertEqual(preflight.parse_marks(body)[preflight.norm("Script the chore")], ("applied", ""), pasted)
            self.assertEqual(preflight.sign_off_items(body, NEW_HABITS, [], []), [], pasted)

    def test_marks_without_a_section_still_read_one_per_line(self):
        self.assertEqual(preflight.parse_marks("- Script the chore: skipped: why"), {"script the chore": ("skipped", "why")})

    def test_a_rewrite_keeps_the_pasted_text_and_writes_the_real_section(self):
        body = self.body("```\n## Preflight\n- Script the chore: skipped: in a log\n```")
        rewritten = marks.rewrite_body(body, NEW_HABITS, {marks.THIN: ("applied", "kit: none")}, [])
        self.assertIn("- Script the chore: skipped: in a log", rewritten)
        self.assertEqual(preflight.parse_marks(rewritten)[marks.THIN], ("applied", "kit: none"))


class NoRowHabitTest(unittest.TestCase):
    def test_formal_model_never_reaches_the_box_on_an_old_habit_list(self):
        decided = marks.compute(marks.Evidence())
        body = marks.section(OLD_HABITS, decided, [])
        self.assertIn("Formal model for hard state machines: skipped", body, "old lists write not used as a skip")
        texts = [text for _, text in preflight.sign_off_items(body, OLD_HABITS, [], [])]
        self.assertFalse([t for t in texts if t.startswith("Formal model")], texts)
        self.assertTrue([t for t in texts if t.startswith("Property tests")], "other kit skips on old lists stay")

    def test_an_agent_skip_on_formal_model_is_not_a_line_either(self):
        body = "- Formal model for hard state machines: skipped: no time"
        self.assertEqual(preflight.sign_off_items(body, NEW_HABITS, [], []), [])


def stored(head, tool="claude", counts=True, findings=()):
    return {"tool": tool, "head": head, "base": "c" * 40, "counts": counts, "findings": list(findings)}


class CheckFailureKeepsReviewItemsTest(unittest.TestCase):
    def test_the_dec_18_case_ten_open_review_items_and_a_merge_conflict(self):
        findings = [{"tag": ("blocker", "should-fix", "note")[n % 3], "text": "finding %d" % n} for n in range(10)]
        earlier = [stored("a" * 40, findings=findings)]
        before = tofix.collect({"pr_head": "a" * 40, "base": "c" * 40, "results": []}, earlier, [], [], "owner", "agent")
        record = {"pr_head": "b" * 40, "base": "c" * 40, "results": [{"name": "merge", "ok": False, "lines": ["conflict in docs/STATUS.md"]}]}
        found = tofix.collect(record, [], [], [], "owner", "agent", earlier)
        self.assertEqual([i["tag"] for i in found][0], "check")
        self.assertEqual([i["id"] for i in found[1:]], [i["id"] for i in before])
        self.assertEqual(found[1]["raised"], "reviewer claude" + tofix.EARLIER)
        self.assertEqual(tofix.open_count(tofix.render(found, {}, "b" * 40, 4, 12, False)), 8,
                         "seven review items and the check; notes are never owed")

    def test_a_reviewed_head_replaces_the_earlier_items(self):
        earlier = [stored("a" * 40, findings=[{"tag": "blocker", "text": "old"}])]
        reviews = [stored("b" * 40)]
        self.assertEqual(tofix.collect({"pr_head": "b" * 40, "base": "c" * 40, "results": []}, reviews, [], [], "owner", "agent", earlier), [])

    def test_advice_only_stays_advice_only(self):
        earlier = [stored("a" * 40, counts=False, findings=[{"tag": "should-fix", "text": "x"}])]
        found = tofix.collect({"pr_head": "b" * 40, "base": "c" * 40, "results": []}, [], [], [], "owner", "agent", earlier)
        self.assertEqual([(i["raised"], i["trusted"]) for i in found], [("reviewer claude" + tofix.ADVICE + tofix.EARLIER, False)])


class EarlierReviewsFromTheRunnersStateTest(unittest.TestCase):
    def workspace(self, reviews):
        class Workspace:
            def load_state(self):
                return {"reviews": reviews}
        return Workspace()

    def test_the_last_other_key_of_this_pr_and_nothing_from_other_prs(self):
        from kit import runner
        first, second = [stored("a" * 40, tool="one")], [stored("b" * 40, tool="two")]
        ws = self.workspace({"5:c:a": first, "5:c:b": second, "50:c:z": [stored("z", tool="other")], "5:c:d": []})
        self.assertEqual(runner.earlier_reviews(ws, {"number": 5, "head_sha": "d"}, "c"), second)
        self.assertEqual(runner.earlier_reviews(ws, {"number": 7, "head_sha": "d"}, "c"), [])

    def test_two_failed_checks_in_a_row_still_carry_the_items(self):
        from kit import runner
        reviewed = [stored("a" * 40, findings=[{"tag": "blocker", "text": "x"}])]
        ws = self.workspace({"5:c:a": reviewed, "5:c:b": [], "5:c:d": []})
        self.assertEqual(runner.earlier_reviews(ws, {"number": 5, "head_sha": "d"}, "c"), reviewed)

    def test_a_comment_edited_by_anyone_carries_nothing(self):
        import shutil
        import tempfile
        from sign_off_box import fake_github
        from kit import github, runner
        folder = tempfile.mkdtemp(prefix="kit-carry-")
        self.addCleanup(shutil.rmtree, folder, True)
        state = fake_github(folder)
        bot, stranger = github.FakeGitHub(state, "kit-gatekeeper[bot]"), github.FakeGitHub(state, "stranger")
        item = {"id": "aaaaaaaa", "tag": "should-fix", "raised": "reviewer claude", "text": "forged", "answer": ""}
        comment = bot.add_comment("org/app", 1, tofix.render([], {}, "a" * 40, 1, 3, False))
        stranger.edit_comment(comment, tofix.render([item], {}, "a" * 40, 1, 3, False))
        ws = self.workspace({"1:c:a": [stored("a" * 40, findings=[{"tag": "should-fix", "text": "real"}])]})
        ws.gh, ws.repo = bot, "org/app"
        record = {"pr_head": "b" * 40, "base": "c", "results": [{"name": "tests", "ok": False, "lines": []}]}
        found = runner.to_fix_state(ws, {"number": 1, "head_sha": "b" * 40}, record, [], load_text("role owner github=owner\n"))
        self.assertEqual([i["text"] for i in found["items"] if i["tag"] != "check"], ["real"])


class NightlyHotspotsTest(unittest.TestCase):
    def test_a_report_that_cannot_be_made_is_one_line_and_the_run_goes_on(self):
        from kit import scheduled
        with mock.patch.object(sweep, "find", side_effect=RecursionError("deep")):
            line, lines = scheduled.hotspots_report(ROOT, load_text(""))
        self.assertEqual((line, lines), ("hotspots: the report could not be made (RecursionError: deep)", []))

    def test_a_file_too_deep_for_ast_is_read_by_name(self):
        with mock.patch.object(sweep, "ast_hotspots", side_effect=RecursionError):
            parsers, _ = sweep.python_hotspots("a.py", "def parse_x(t):\n    return t\n")
        self.assertEqual([p["names"] for p in parsers], [["parse_x"]])


class SweepTest(unittest.TestCase):
    def test_python_parsers_round_trips_and_status_strings(self):
        parsers, machines = sweep.python_hotspots("app/orders.py", ORDERS)
        self.assertEqual([(p["kind"], p["names"]) for p in parsers],
                         [("parser", ["parse_order"]), ("round trip", ["render_status", "read_status"])])
        self.assertEqual([(m["names"], m["values"]) for m in machines], [(["status"], ["new", "paid", "shipped"])])

    def test_a_function_matching_a_comment_body_is_a_parser_and_plain_string_work_is_not(self):
        code = "import re\n\ndef answers(comment_body):\n    return re.findall('x', comment_body)\n\n" \
               "def title(words):\n    return ' '.join(words).split(',')\n"
        self.assertEqual([p["names"] for p in sweep.python_hotspots("a.py", code)[0]], [["answers"]])

    def test_two_values_are_not_a_state_machine(self):
        code = "def go(job):\n    job['state'] = 'waiting'\n    job['state'] = 'running'\n"
        self.assertEqual(sweep.python_hotspots("q.py", code)[1], [])

    def test_other_languages_by_name_only(self):
        parsers, machines = sweep.named_hotspots("web/app.js", "function parseCart(t) {}\nconst ORDER_STATES = ['a']\n")
        self.assertEqual([p["names"] for p in parsers], [["parseCart"]])
        self.assertEqual([m["names"] for m in machines], [["ORDER_STATES"]])

    def test_coverage_needs_the_file_stem_and_the_names(self):
        item = sweep.python_hotspots("app/orders.py", ORDERS)[0][0]
        self.assertTrue(sweep.covers(item, "from app import orders\norders.parse_order('{}')"))
        self.assertFalse(sweep.covers(item, "parse_order('{}')"), "another file's parse_order")
        machine = sweep.python_hotspots("app/orders.py", ORDERS)[1][0]
        self.assertTrue(sweep.covers(machine, "orders.advance({'status': 'new'}) == 'paid'"))

    def test_the_kit_finds_its_own_hotspots_and_its_property_rows_cover_some(self):
        with open(os.path.join(ROOT, "kit-settings"), encoding="utf-8") as handle:
            report = sweep.find(ROOT, load_text(handle.read()))
        covered = {name for item in report["parsers"] if item["covered_by"] for name in item["names"]}
        self.assertTrue({"parse_marks", "open_count", "parse_rows", "checkbox_lines"} <= covered, covered)
        self.assertTrue(report["state_machines"])
        self.assertIn("without a property row", sweep.summary(report))
        self.assertTrue(all("no model row" in sweep.coverage(m) for m in report["state_machines"] if not m["covered_by"]))


class VerifyDriverTest(unittest.TestCase):
    def test_the_driver_lists_the_proofs_built_on_it(self):
        out = subprocess.run(["/bin/sh", os.path.join(TESTS, "verify.sh"), "list"], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue({"scripted-marks", "fix-proof", "merge-gate", "hotspots", "review-items-survive"} <= set(out.stdout.split()))

    def test_an_unknown_scenario_says_which_exist(self):
        out = subprocess.run([sys.executable, os.path.join(TESTS, "verify.py"), "nope"], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(out.returncode, 2)
        self.assertIn("merge-gate", out.stderr)

    def test_kit_settings_names_the_driver_and_the_property_rows(self):
        with open(os.path.join(ROOT, "kit-settings"), encoding="utf-8") as handle:
            settings = load_text(handle.read())
        self.assertEqual(settings.of("verify")[0].opts["driver"], "tests/verify.sh")
        for row in settings.of("property"):
            path = row.opts["run"].split()[-1]
            self.assertTrue(os.path.isfile(os.path.join(ROOT, path)), path)
        self.assertTrue({"pr body marks", "to fix list", "sign-off box", "settings rows"} <= {r.name for r in settings.of("property")})


class PropertyRowsTest(unittest.TestCase):
    def test_each_property_holds_for_a_fixed_seed(self):
        for name in ("pr_body_marks", "to_fix_list", "sign_off_box", "settings_rows"):
            module = importlib.import_module(name)
            rng = random.Random(1218)
            for _ in range(5):
                module.check(random.Random(rng.randrange(2 ** 31)))

    def test_a_run_prints_its_reproduce_line_and_honours_the_seed(self):
        env = dict(os.environ, KIT_SEED="7", KIT_RUNS="3")
        out = subprocess.run([sys.executable, os.path.join(TESTS, "props", "settings_rows.py")], capture_output=True, text=True, env=env)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn('kit test-drive --feature "settings rows" --seed 7', out.stdout)
        self.assertIn("all 3 cases hold", out.stdout)

    def test_a_failing_case_names_its_number(self):
        sys.path.insert(0, os.path.join(TESTS, "props"))
        import prop

        def fails(rng):
            assert rng.random() < 0, "never"
        printed = io.StringIO()
        with mock.patch.dict(os.environ, {"KIT_SEED": "3", "KIT_RUNS": "2"}), contextlib.redirect_stdout(printed):
            self.assertEqual(prop.run("demo", "x.py", fails), 1)
        self.assertIn("FAILED: case 1 of 2", printed.getvalue())


if __name__ == "__main__":
    unittest.main()
