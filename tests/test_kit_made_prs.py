"""Every PR the kit opens goes through one step that refuses an incomplete preflight list."""
import io
import os
import re
import tempfile
import unittest
import zipfile

import harness

from kit import errors, lockfile, prcmd, preflight, upgrade

HABITS = [h for h, _ in preflight.HABITS]
SRC = os.path.join(os.path.dirname(os.path.abspath(harness.__file__)), "..", "src", "kit")


class RecordingGitHub:
    def __init__(self, existing=None):
        self.existing = existing
        self.created, self.updated, self.renamed = [], [], None

    def find_pr(self, repo, head):
        return self.existing

    def create_pr(self, repo, head, base, title, body):
        self.created.append(body)
        return 7

    def update_pr(self, repo, number, title=None, body=None):
        self.updated.append((number, body))
        self.renamed = title


class KitMadeTest(unittest.TestCase):
    def test_pending_review_is_neither_a_skip_nor_an_approval(self):
        habits = HABITS + ["Check the fixture"]
        body = prcmd.build_body("t", "s", "session: x", [], habits, "", kit_made="upgrade")
        self.assertIn("Peer review (fresh session): pending:", body)
        self.assertNotIn("skipped: pending:", body)
        self.assertEqual(preflight.check_body(body, habits), [])
        skips = dict((text.split(":")[0], kind) for kind, text in preflight.sign_off_items(body, habits, [], []))
        self.assertNotIn("Peer review (fresh session)", skips)
        self.assertNotIn("Formal model for hard state machines", skips)
        self.assertEqual(skips["Check the fixture"], "skip")
        self.assertTrue(preflight.check_body("- ⬜ Check the fixture: pending: later", ["Check the fixture"]))

    def test_kit_made_marks_every_habit_and_pass_the_check(self):
        body = preflight.template(HABITS, preflight.kit_made(HABITS, "version bump only"))
        self.assertEqual(preflight.check_body(body, HABITS), [])
        marks = preflight.parse_marks(body)
        self.assertEqual(marks[preflight.norm("Script the chore")][0], "applied")
        self.assertEqual(marks[preflight.norm("Plan and design first")], ("skipped", "version bump only"))

    def test_an_incomplete_list_is_refused_and_nothing_is_opened(self):
        gh = RecordingGitHub()
        with self.assertRaises(errors.KitError) as caught:
            prcmd.open_or_update(gh, "org/app", "kit/upgrade-release-5", "main", "t", preflight.template(HABITS, {}), HABITS)
        self.assertIn("incomplete preflight list", str(caught.exception))
        self.assertEqual(gh.created, [])

    def test_an_open_pr_is_updated_not_opened_twice(self):
        gh = RecordingGitHub({"number": 3, "body": ""})
        body = preflight.template(HABITS, preflight.kit_made(HABITS, "scheduled run"))
        self.assertEqual(prcmd.open_or_update(gh, "org/app", "kit/nightly", "main", "t", body, HABITS), (3, True))
        self.assertEqual((gh.created, gh.updated), ([], [(3, body)]))
        self.assertIsNone(gh.renamed, "an update keeps the PR's title")

    def test_kit_pr_title_renames_an_open_pr(self):
        gh = RecordingGitHub({"number": 3, "body": "", "title": "old"})
        prcmd.open_or_update(gh, "org/app", "fix", "main", "New name", "body", None, rename=True)
        self.assertEqual(gh.renamed, "New name")
        gh = RecordingGitHub({"number": 3, "body": "", "title": "New name"})
        prcmd.open_or_update(gh, "org/app", "fix", "main", "New name", "body", None, rename=True)
        self.assertIsNone(gh.renamed, "the same title is not sent again")

    def test_upgrade_body_keeps_a_mark_the_caller_passed(self):
        body = prcmd.build_body("t", "s", "session: x", [], HABITS, "", ["Plan and design first: applied"], kit_made="bump")
        self.assertEqual(preflight.check_body(body, HABITS), [])
        self.assertEqual(preflight.parse_marks(body)[preflight.norm("Plan and design first")], ("applied", ""))

    def test_the_kit_release_lines_say_when_the_files_disagree_and_where_the_published_checksum_is(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(upgrade.release_lines(root), [], "no kit files, no lines")
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as archive:
                archive.writestr("kit/_version.py", "VERSION = 'release-5'\n")
            with open(os.path.join(root, "kit.pyz"), "wb") as handle:
                handle.write(b"#!/usr/bin/env python3\n" + data.getvalue())
            with open(os.path.join(root, "kit.pyz"), "rb") as handle:
                digest = lockfile.checksum(handle.read())

            def lines(lock):
                with open(os.path.join(root, "kit.lock"), "w") as handle:
                    handle.write(lockfile.render(lock))
                return upgrade.release_lines(root)

            good = lines({"version": "release-5", "checksum": digest, "source": "https://example.test/releases/download/"})
            self.assertEqual(good[2:], ["- kit.pyz is %s, the checksum kit.lock pins" % digest,
                                        "- kit.pyz names itself release-5, the version kit.lock pins",
                                        "- published checksum to compare: https://example.test/releases/download/release-5/kit.pyz.sha256", ""])
            bad = lines({"version": "release-6", "checksum": "sha256:" + "0" * 64})
            self.assertEqual(bad[2:], ["- kit.pyz is %s, which does NOT match kit.lock (sha256:%s)" % (digest, "0" * 64),
                                       "- kit.pyz names itself release-5, which does NOT match kit.lock (release-6)", ""])
            with open(os.path.join(root, "kit.pyz"), "wb") as handle:
                handle.write(b"not an archive")
            self.assertIn("- kit.pyz names itself nothing, which does NOT match kit.lock (release-6)", upgrade.release_lines(root))

    def test_only_the_shared_step_opens_a_pr(self):
        callers = []
        for name in sorted(os.listdir(SRC)):
            if name.endswith(".py") and name not in ("prcmd.py", "github.py"):
                with open(os.path.join(SRC, name), encoding="utf-8") as handle:
                    if re.search(r"\.create_pr\(", handle.read()):
                        callers.append(name)
        self.assertEqual(callers, [], "open PRs with prcmd.open_or_update so the preflight list is checked first (this lint looks only for .create_pr( calls)")


if __name__ == "__main__":
    unittest.main()
