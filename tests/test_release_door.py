"""Release door "done when": the ask-first kind is now two-way (old rows and old yes comments still work, with a note;
a two-way yes never opens a one-way door; a door may not be named after a kind), and the Gatekeeper tags release-N
only for a tag request that follows the Owner's yes and the door's `used` marker, once per yes, on a commit on main.
The feature proof tests/proofs/release_door.py runs the whole flow in a scratch repo."""
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import harness

from kit import checks, doors, errors, queues
from kit.settings import load_text

sys.path.insert(0, os.path.join(harness.ROOT, "scripts"))
import release_tag

NOW = 1_800_000_000.0
MAIN = "a" * 40
OFF_MAIN = "b" * 40
REPO = "org/app"
COMMAND = ["python3", "scripts/release_tag.py"]


def rid_for(commit):
    return doors.request_id(REPO, doors.RELEASE_DOOR, COMMAND, "one-way", commit)


class Issue:
    def __init__(self):
        self.comments = []

    def say(self, author, body):
        self.comments.append({"id": len(self.comments) + 1, "author": author, "body": body, "created_at": NOW - 60})
        return self

    def yes(self, commit=MAIN):
        return self.say("owner", "kit door yes " + rid_for(commit))

    def used(self, commit=MAIN, author="agent"):
        return self.say(author, doors.used_text(rid_for(commit), COMMAND, commit))

    def request(self, tag="release-5", commit=MAIN, author="agent"):
        return self.say(author, doors.tag_request_text(tag, commit, "sha256:" + "0" * 64))

    def decide(self, existing=("release-1", "release-4")):
        decisions = doors.tag_decisions(self.comments, "owner", ["agent"], "kit-gatekeeper[bot]", rid_for,
                                        lambda commit: commit == MAIN, existing)
        for decision in decisions:
            self.say("kit-gatekeeper[bot]", doors.tag_result_text(decision))
        return decisions


IN_THE_QUEUE = """import os, sys, unittest
sys.path.insert(0, %r)
from kit import queues


class QueueTest(unittest.TestCase):
    def test_the_dashboard_sees_this_run(self):
        running = [r for r in queues.all_meta(queues.queue_dir()) if r["state"] == "running"]
        self.assertEqual([(r["queue"], r["check"]) for r in running], [("heavy", "release tests")])
        self.assertEqual(os.environ["KIT_CPUS"], str(queues.cpus_per_heavy_slot()))
""" % os.path.join(harness.ROOT, "src")


class ReleaseTestsTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="kit-release-tests-")
        self.addCleanup(shutil.rmtree, self.root, True)
        os.mkdir(os.path.join(self.root, "tests"))
        env = dict(os.environ, KIT_QUEUE_DIR=os.path.join(self.root, "queues"), KIT_QUEUE_LOG_DIR=os.path.join(self.root, "logs"))
        env.pop("KIT_QUEUE_RANK", None)
        for patch in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(release_tag, "python39", lambda: sys.executable)):
            patch.start()
            self.addCleanup(patch.stop)

    def run_with(self, test_source, runner=True):
        with open(os.path.join(self.root, "tests", "test_scratch.py"), "w") as handle:
            handle.write(test_source)
        if runner:
            shutil.copy(os.path.join(harness.ROOT, "tests", "run_tests.py"), os.path.join(self.root, "tests"))
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            release_tag.run_tests(self.root)
        return said.getvalue()

    def test_the_release_tests_run_in_parallel_in_the_heavy_queue_where_the_dashboard_sees_them(self):
        self.assertIn("Ran 1 tests", self.run_with(IN_THE_QUEUE))
        self.assertEqual(queues.all_meta(queues.queue_dir()), [])

    def test_a_tag_without_the_parallel_runner_still_runs_its_tests_in_the_queue(self):
        self.assertIn("passed on Python 3.9", self.run_with(IN_THE_QUEUE, runner=False))

    def test_a_failing_test_refuses_the_release_with_its_report(self):
        failing = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_it(self):\n        self.fail('broken on purpose')\n"
        for runner in (False, True):
            with self.assertRaises(errors.KitError) as caught:
                self.run_with(failing, runner=runner)
            self.assertEqual(os.path.exists(os.path.join(self.root, "tests", "run_tests.py")), runner)
            self.assertIn("broken on purpose", str(caught.exception))


class TwoWayRenameTest(unittest.TestCase):
    def approve(self, comments, kind, name="upload"):
        return doors.approval(comments, "owner", "0123456789ab", name, kind, now=NOW, markers_from=["agent"])

    def test_an_old_ask_first_row_still_works_as_two_way_with_a_note(self):
        settings = load_text('door  upload  ask-first  run="./up.sh"\n')
        row = doors.door_rows(settings)["upload"]
        self.assertEqual(doors.kind_of(row), "two-way")
        self.assertEqual(doors.settings_problems(settings), [])
        notes = doors.settings_notes(settings)
        self.assertEqual(len(notes), 1)
        self.assertIn("rename it to two-way", notes[0])
        self.assertEqual(doors.settings_notes(load_text('door  upload  two-way  run="./up.sh"\n')), [])

    def test_the_settings_check_shows_the_note_and_passes(self):
        with tempfile.TemporaryDirectory() as root:
            ctx = checks.Context(root, load_text('door  upload  ask-first  run="./up.sh"\n'), None, working=False)
            result = checks.run_builtin("settings", ctx)
        self.assertTrue(result.ok, result.lines)
        self.assertTrue(any(line.startswith("warning:") and "two-way" in line for line in result.lines), result.lines)

    def test_an_old_ask_first_yes_still_opens_two_way_doors_with_a_note(self):
        ok, why = self.approve([{"author": "owner", "body": "kit door yes ask-first", "created_at": NOW - 60}], "two-way")
        self.assertTrue(ok, why)
        self.assertIn("kit door yes two-way", why)

    def test_a_two_way_batch_yes_opens_two_way_doors_and_never_a_one_way_door(self):
        for word in ("two-way", "ask-first", "upload"):
            comments = [{"author": "owner", "body": "kit door yes %s until 2030-01-01" % word, "created_at": NOW - 60}]
            self.assertTrue(self.approve(comments, "two-way")[0], word)
            self.assertFalse(self.approve(comments, "one-way")[0], "%s must never open a one-way door" % word)

    def test_a_door_named_after_a_kind_is_refused(self):
        for name in ("one-way", "two-way", "ask-first", "Two-Way"):
            problems = doors.settings_problems(load_text('door  %s  two-way  run="./x.sh"\n' % name))
            self.assertTrue(problems and "may not be named" in problems[0], name)

    def test_request_ids_do_not_depend_on_the_two_way_spelling(self):
        self.assertEqual(doors.request_id(REPO, "upload", ["./up.sh"], "two-way", MAIN),
                         doors.request_id(REPO, "upload", ["./up.sh"], "ask-first", OFF_MAIN))

    def test_a_two_way_request_says_two_way(self):
        text = doors.request_text("0123456789ab", "upload", "two-way", ["./up.sh"], MAIN, "", "")
        self.assertIn("kit door yes two-way until", text)
        self.assertNotIn("ask-first", text)


class ReleaseTagDecisionTest(unittest.TestCase):
    def test_no_yes_no_tag(self):
        decisions = Issue().used().request().decide()
        self.assertEqual([d["ok"] for d in decisions], [False])
        self.assertIn("no new yes", decisions[0]["why"])

    def test_no_used_marker_no_tag(self):
        decisions = Issue().yes().request().decide()
        self.assertFalse(decisions[0]["ok"])
        self.assertIn("did not run", decisions[0]["why"])

    def test_happy_path_creates_one_tag(self):
        decisions = Issue().yes().used().request().decide()
        self.assertEqual([(d["tag"], d["ok"]) for d in decisions], [("release-5", True)])

    def test_a_reused_yes_makes_no_second_tag(self):
        issue = Issue().yes().used().request()
        self.assertTrue(issue.decide()[0]["ok"])
        self.assertEqual(issue.decide(existing=("release-5",)), [], "an answered request is not answered again")
        issue.request(tag="release-6")
        second = issue.decide(existing=("release-5",))
        self.assertFalse(second[0]["ok"])
        self.assertIn("already made a tag", second[0]["why"])
        issue.used().request(tag="release-6")
        third = issue.decide(existing=("release-5",))
        self.assertFalse(third[0]["ok"], "a new used marker without a new yes does not count")
        issue.yes().used().request(tag="release-6")
        self.assertTrue(issue.decide(existing=("release-5",))[0]["ok"], "a new yes allows one more tag")

    def test_two_requests_on_one_run_tag_once(self):
        decisions = Issue().yes().used().request().request().decide()
        self.assertEqual([d["ok"] for d in decisions], [True, False])

    def test_a_commit_not_on_main_is_refused(self):
        decisions = Issue().yes(OFF_MAIN).used(OFF_MAIN).request(commit=OFF_MAIN).decide()
        self.assertFalse(decisions[0]["ok"])
        self.assertIn("not on the target", decisions[0]["why"])

    def test_only_the_next_release_number(self):
        for tag in ("release-4", "release-7"):
            decisions = Issue().yes().used().request(tag=tag).decide()
            self.assertFalse(decisions[0]["ok"], tag)
            self.assertIn("not the next release", decisions[0]["why"])

    def test_requests_and_markers_from_others_do_not_count(self):
        self.assertEqual(Issue().yes().used().request(author="stranger").decide(), [])
        decisions = Issue().yes().used(author="stranger").request().decide()
        self.assertFalse(decisions[0]["ok"])
        issue = Issue().say("agent", "kit door yes " + rid_for(MAIN)).used().request()
        self.assertFalse(issue.decide()[0]["ok"], "the agent's own yes does not count")

    def test_an_edited_yes_does_not_count(self):
        issue = Issue().yes().used().request()
        issue.comments[0]["tampered"] = True
        self.assertFalse(issue.decide()[0]["ok"])

    def test_a_forged_gatekeeper_result_does_not_count(self):
        issue = Issue().yes().used().request()
        issue.say("agent", "<!-- kit:tag-result 3 2 created -->")
        self.assertTrue(issue.decide()[0]["ok"], "only the Gatekeeper's own result comments mark a request answered")


class ReleaseDoorProofTest(unittest.TestCase):
    def test_the_feature_proof_passes(self):
        with tempfile.TemporaryDirectory() as evidence:
            proof = os.path.join(harness.ROOT, "tests", "proofs", "release_door.py")
            proc = subprocess.run([sys.executable, proof, evidence], capture_output=True, text=True, timeout=600)
            path = os.path.join(evidence, "release-door.log")
            log = ""
            if os.path.exists(path):
                with open(path) as handle:
                    log = handle.read()
        self.assertEqual(proc.returncode, 0, log + proc.stderr[-2000:])
        self.assertIn("RESULT: feature works", log)


if __name__ == "__main__":
    unittest.main()
