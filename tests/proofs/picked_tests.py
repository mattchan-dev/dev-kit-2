"""Feature proof for "picked tests": an agent runs `kit check` on a sandbox repo whose tests row has `pick=trace`.
The first run runs every test and builds the map. After that each run names the tests it picked, and the tests log
which of them really ran: an edited function runs only the tests that called it, also through a subprocess; an edit
outside any function runs every test that touched the file; a docs edit runs only its suite's tests; a new test runs on
its own; a failing test runs on every check until it passes; a runner change or `--all-tests` runs everything; a new
module nothing names runs no tests, and one named like a standard module runs everything.
Saves the table and kit's output to KIT_EVIDENCE_DIR."""
import os
import sys

TESTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TESTS)

from harness import Sandbox, fake_os_users

SETTINGS = ('check unit run="cd tests && python3 run_tests.py --workers 2" queue=standard pick=trace pick-all=tests/run_tests.py\n'
            'suite guide folders=docs/guide/ tests=test_text\n'
            'level proof checks=unit queue=standard trigger=any\n')

CALC = '''LIMIT = 100


def add(a, b):
    return min(a + b, LIMIT)


def mul(a, b):
    return min(a * b, LIMIT)
'''

TEXT = '''def shout(word):
    return word.upper() + "!"


if __name__ == "__main__":
    import sys
    print(shout(sys.argv[1]))
'''

NOTE = '''import os


def note(test):
    with open(os.environ["PROOF_RAN_LOG"], "a") as handle:
        handle.write(test.id() + "\\n")
'''

TEST_CALC = '''import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from note import note
from app import calc


class CalcTest(unittest.TestCase):
    def test_add(self):
        note(self)
        self.assertEqual(calc.add(2, 3), 5)

    def test_mul(self):
        note(self)
        self.assertEqual(calc.mul(2, 3), 6)
'''

TEST_TEXT = '''import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from note import note


class TextTest(unittest.TestCase):
    def test_title_case(self):
        note(self)
        self.assertEqual("ab".title(), "Ab")
'''

TEST_CLI = '''import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from note import note


class CliTest(unittest.TestCase):
    def test_shout_from_the_command_line(self):
        note(self)
        out = subprocess.run([sys.executable, "-m", "app.text", "hi"], cwd=ROOT, capture_output=True, text=True).stdout
        self.assertEqual(out.strip(), "HI!")
'''

TEST_NEW = '''import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from note import note


class NewTest(unittest.TestCase):
    def test_brand_new(self):
        note(self)
        self.assertTrue(True)
'''

ALL = ["test_calc.CalcTest.test_add", "test_calc.CalcTest.test_mul", "test_cli.CliTest.test_shout_from_the_command_line",
       "test_text.TextTest.test_title_case"]


def main() -> int:
    evidence = os.environ.get("KIT_EVIDENCE_DIR") or os.path.join(os.getcwd(), ".kit", "evidence")
    os.makedirs(evidence, exist_ok=True)
    sb = Sandbox(extra_settings=SETTINGS)
    try:
        cache = os.path.join(sb.dir, "cache")
        os_users = fake_os_users(sb.dir)
        ran_log = os.path.join(sb.dir, "ran.log")
        sb.branch("work")
        runner = open(os.path.join(TESTS, "run_tests.py")).read()
        files = {".gitignore": "__pycache__/\ntests/.test-times.json\n", "app/__init__.py": "", "app/calc.py": CALC, "app/text.py": TEXT, "docs/guide/intro.md": "Intro\n",
                 "tests/run_tests.py": runner, "tests/note.py": NOTE, "tests/test_calc.py": TEST_CALC,
                 "tests/test_text.py": TEST_TEXT, "tests/test_cli.py": TEST_CLI}
        sb.commit(files, "toy project with tests")

        def check(label, *extra):
            if os.path.exists(ran_log):
                os.remove(ran_log)
            out = sb.kit_run(["check", "--level", "proof", "--no-cache"] + list(extra), sb.agent, "agent", check=False,
                             KIT_CACHE_DIR=cache, PROOF_RAN_LOG=ran_log, **os_users)
            ran = sorted(open(ran_log).read().split()) if os.path.exists(ran_log) else []
            text = (out.stdout + out.stderr).strip()
            pick = next((l.strip() for l in text.splitlines() if l.strip().startswith(("picked", "all tests"))), "")
            return {"label": label, "code": out.returncode, "ran": ran, "pick": pick, "output": text}

        def edit(path, old, new):
            full = os.path.join(sb.agent, path)
            with open(full) as handle:
                text = handle.read()
            with open(full, "w") as handle:
                handle.write(text.replace(old, new, 1))

        steps = []
        steps.append(check("first run builds the map"))
        steps.append(check("no edits"))
        edit("app/calc.py", "return min(a * b, LIMIT)", "result = a * b\n    return min(result, LIMIT)")
        steps.append(check("edit inside mul()"))
        edit("app/text.py", 'return word.upper() + "!"', 'loud = word.upper()\n    return loud + "!"')
        steps.append(check("edit inside shout(), only run through a subprocess"))
        edit("app/calc.py", "LIMIT = 100", "LIMIT = 1000")
        steps.append(check("edit outside any function in calc.py"))
        sb.write(sb.agent, "docs/guide/intro.md", "Intro, longer\n")
        steps.append(check("docs edit in a suite's folder (tests=test_text)"))
        sb.write(sb.agent, "tests/test_new.py", TEST_NEW)
        steps.append(check("a new test file"))
        edit("app/calc.py", "result = a * b", "result = a * b + 1")
        steps.append(check("a bug in mul()"))
        sb.write(sb.agent, "docs/notes.md", "Unrelated\n")
        steps.append(check("unrelated docs edit while mul() still fails"))
        edit("app/calc.py", "result = a * b + 1", "result = a * b")
        steps.append(check("the bug fixed"))
        edit("tests/run_tests.py", '"""Run every test', '"""Run every single test')
        steps.append(check("the test runner changed (pick-all)"))
        steps.append(check("--all-tests", "--all-tests"))
        (cold, idle, mul, shout, module, docs, new, bug, still, fixed, runner_change, forced) = steps
        everything = sorted(ALL + ["test_new.NewTest.test_brand_new"])
        checks = [
            ("the first run runs every test and builds the map", cold["ran"] == ALL and "no picking map yet" in cold["pick"], cold["ran"]),
            ("no edits since the last pass runs no tests", idle["ran"] == [] and idle["code"] == 0, idle["ran"]),
            ("an edit inside mul() runs only the test that calls mul()", mul["ran"] == ["test_calc.CalcTest.test_mul"], mul["ran"]),
            ("an edit inside shout() runs the test that reaches it through a subprocess",
             shout["ran"] == ["test_cli.CliTest.test_shout_from_the_command_line"], shout["ran"]),
            ("an edit outside any function runs every test that touched calc.py",
             module["ran"] == ["test_calc.CalcTest.test_add", "test_calc.CalcTest.test_mul"], module["ran"]),
            ("a docs edit runs only its suite's tests", docs["ran"] == ["test_text.TextTest.test_title_case"], docs["ran"]),
            ("a new test runs on its own", new["ran"] == ["test_new.NewTest.test_brand_new"], new["ran"]),
            ("a bug fails the check", bug["code"] != 0 and "test_calc.CalcTest.test_mul" in bug["ran"], bug["code"]),
            ("a failing test runs again on the next check, even for an unrelated edit",
             still["code"] != 0 and "test_calc.CalcTest.test_mul" in still["ran"], still["ran"]),
            ("once fixed, the check passes", fixed["code"] == 0 and "test_calc.CalcTest.test_mul" in fixed["ran"], fixed["ran"]),
            ("a change to the test runner runs every test", runner_change["ran"] == everything, runner_change["ran"]),
            ("--all-tests runs every test", forced["ran"] == everything and forced["code"] == 0, forced["ran"]),
        ]
        sb.write(sb.agent, "app/extra_helpers.py", "def helper():\n    return 1\n")
        fresh = check("a new module nothing names yet")
        checks.append(("a new module nothing names runs no tests", fresh["ran"] == [] and fresh["code"] == 0, fresh["ran"]))
        steps.append(fresh)
        sb.write(sb.agent, "app/json.py", "X = 1\n")
        shadow = check("a new module named like a standard one (app/json.py)")
        checks.append(("a new module that could shadow a standard one runs every test",
                       shadow["ran"] == everything and "could shadow" in shadow["pick"], shadow["pick"]))
        steps.append(shadow)
        sb.write(sb.agent, "docs/guide/intro.md", "Intro, longer still\n")
        still_failing_free = check("after the fix, an unrelated docs edit")
        checks.append(("after the fix, the test that failed is not picked any more",
                       "test_calc.CalcTest.test_mul" not in still_failing_free["ran"], still_failing_free["ran"]))
        steps.append(still_failing_free)
        table = ["%-58s %-5s %s" % ("step", "exit", "tests that ran")]
        table += ["%-58s %-5d %s" % (s["label"], s["code"], ", ".join(t.split(".")[-1] for t in s["ran"]) or "(none)") for s in steps]
        report = table + ["", "checks:"] + ["%s  %s (saw %s)" % ("ok  " if ok else "FAIL", label, seen) for label, ok, seen in checks]
        with open(os.path.join(evidence, "picked-tests.txt"), "w") as handle:
            handle.write("\n".join(report) + "\n")
        with open(os.path.join(evidence, "kit-check-output.log"), "w") as handle:
            for s in steps:
                handle.write("== %s (exit %d)\n%s\n\n" % (s["label"], s["code"], s["output"]))
        print("\n".join(report))
        return 0 if all(ok for _, ok, _ in checks) else 1
    finally:
        sb.cleanup()


if __name__ == "__main__":
    sys.exit(main())
