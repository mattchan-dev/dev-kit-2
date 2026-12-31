"""Publish on tag "done when": the kit release workflow's script publishes kit.pyz and kit.pyz.sha256 for a release-N
tag only when its build matches the kit.pyz the Owner said yes to at the release door (or the Owner started the run
by hand for a tag with no door record), and never replaces a kit.pyz that is already published."""
import hashlib
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

import harness

from kit import doors, errors
from kit.settings import load_text

SPEC = importlib.util.spec_from_file_location("publish_release", os.path.join(harness.ROOT, "scripts", "publish_release.py"))
publish_release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publish_release)

TAG = "release-9"
REPO = "org/app"
GATEKEEPER = "kit-gatekeeper[bot]"
SETTINGS = "role owner github=owner\nrole agent github=agent\nrole gatekeeper app=kit-gatekeeper can-write=main\n"


def read(path):
    with open(path, "rb") as handle:
        return handle.read()


def git(root, *args):
    return subprocess.run(["git"] + list(args), cwd=root, capture_output=True, text=True, check=True).stdout.strip()


class FakeIssue:
    def __init__(self):
        self.comments, self.editors = [], {}

    def say(self, author, body, edited_by=None):
        comment = {"id": len(self.comments) + 1, "author": author, "body": body, "edited": bool(edited_by)}
        self.comments.append(comment)
        self.editors[comment["id"]] = [{"editor": author}] + ([{"editor": edited_by}] if edited_by else [])
        return comment["id"]

    def door_tagged(self, commit, checksum, tag=TAG, requester="agent", gatekeeper=GATEKEEPER, edited_by=None,
                    result_edited_by=None):
        request = self.say(requester, doors.tag_request_text(tag, commit, checksum), edited_by)
        self.say(gatekeeper, doors.tag_result_text({"request": request, "used": request - 1, "ok": True, "tag": tag,
                                                    "commit": commit, "why": ""}), result_edited_by)

    def find_issue(self, repo, title, authors=None):
        return 7 if repo == REPO and title == doors.ISSUE_TITLE else None

    def list_comments(self, repo, number):
        return [dict(c) for c in self.comments]

    def comment_revisions(self, repo, comment_id):
        return self.editors[comment_id]


class FakeReleases:
    def __init__(self, published=None):
        self.published, self.calls = dict(published or {}), []

    def assets(self, tag):
        return None if tag not in self.published else sorted(self.published[tag])

    def published_asset(self, tag, name):
        return self.published[tag][name]

    def create(self, tag, files, notes):
        self.calls.append(("create", tag, [os.path.basename(f) for f in files], notes))
        self.published[tag] = {os.path.basename(f): read(f) for f in files}

    def upload(self, tag, files):
        self.calls.append(("upload", tag, [os.path.basename(f) for f in files]))
        for f in files:
            self.published[tag][os.path.basename(f)] = read(f)


class PublishReleaseTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="kit-publish-test-")
        self.addCleanup(shutil.rmtree, self.root, True)
        shutil.copytree(os.path.join(harness.ROOT, "src", "kit"), os.path.join(self.root, "src", "kit"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        os.makedirs(os.path.join(self.root, "scripts"))
        shutil.copy(os.path.join(harness.ROOT, "scripts", "build_pyz.py"), os.path.join(self.root, "scripts"))
        with open(os.path.join(self.root, "kit-settings"), "w", encoding="utf-8") as handle:
            handle.write(SETTINGS.replace("github=owner", "github=mallory"))
        git(self.root, "init", "-q")
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "kit")
        git(self.root, "tag", TAG)
        self.commit = git(self.root, "rev-parse", "HEAD")
        self.out = os.path.join(self.root, "dist")
        os.makedirs(self.out)
        self.built = subprocess.run([sys.executable, os.path.join(self.root, "scripts", "build_pyz.py"), "--version", TAG,
                                     "--out", os.path.join(self.root, "expected.pyz")],
                                    capture_output=True, text=True, check=True).stdout.strip()
        self.issue, self.releases, self.said, self.tested = FakeIssue(), FakeReleases(), [], []

    def publish(self, manual=False, tag=TAG, started_by="owner"):
        settings = load_text(SETTINGS)
        publish_release.build(self.root, tag, manual, started_by, settings, self.out, self.tested.append,
                              lambda: sys.executable, self.said.append)
        return publish_release.publish(self.root, tag, manual, started_by, settings, self.issue, REPO, self.releases,
                                       self.out, self.said.append)

    def refused(self, needle, **kwargs):
        with self.assertRaises(errors.KitError) as caught:
            self.publish(**kwargs)
        self.assertIn(needle, str(caught.exception))
        self.assertEqual([c for c in self.releases.calls if c[0] == "create"], [])

    def test_a_door_tag_whose_build_matches_the_yes_is_published_with_its_checksum_file(self):
        self.issue.door_tagged(self.commit, self.built)
        self.assertEqual(self.publish(), self.built)
        self.assertEqual(self.tested, [self.root])
        (kind, tag, names, notes), = self.releases.calls
        self.assertEqual((kind, tag, names), ("create", TAG, ["kit.pyz", "kit.pyz.sha256", "install.sh"]))
        self.assertIn("kit upgrade --to %s --source https://github.com/%s/releases/download" % (TAG, REPO), notes)
        files = self.releases.published[TAG]
        self.assertEqual("sha256:" + hashlib.sha256(files["kit.pyz"]).hexdigest(), self.built)
        self.assertEqual(files["kit.pyz.sha256"].decode(), "%s  kit.pyz\n" % self.built.split(":", 1)[1])

    def test_a_build_that_differs_from_the_yes_is_refused(self):
        self.issue.door_tagged(self.commit, "sha256:" + "0" * 64)
        self.refused("the Owner said yes to sha256:" + "0" * 64)
        self.assertEqual(self.releases.calls, [])

    def test_a_tag_with_no_door_record_is_published_only_from_a_manual_run(self):
        self.refused("starts the kit release workflow by hand")
        self.assertEqual(self.publish(manual=True), self.built)
        self.assertEqual(self.releases.calls[0][:3], ("create", TAG, ["kit.pyz", "kit.pyz.sha256", "install.sh"]))
        self.assertTrue(any("the Owner (owner) started this run by hand" in line for line in self.said), self.said)

    def test_a_run_started_by_hand_by_anyone_but_the_owner_is_refused_before_anything_runs(self):
        for someone in ("agent", "kit-gatekeeper[bot]", "mallory", ""):
            self.refused("only the Owner (owner) may start a publish by hand", manual=True, started_by=someone)
        self.assertEqual(self.tested, [])
        self.assertEqual(self.releases.calls, [])

    def test_the_tags_kit_settings_cannot_name_a_new_owner_for_a_hand_started_run(self):
        owner = load_text(read(os.path.join(harness.ROOT, "kit-settings")).decode()).role_login("owner")
        self.assertNotEqual(owner, "mallory")
        for step, folder in (("build", "--out"), ("publish", "--built")):
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, {"GH_TOKEN": "test-token", "GH_REPO": REPO}), redirect_stderr(stderr), \
                    mock.patch("shutil.which", return_value=None):
                code = publish_release.main([step, "--tag", TAG, "--tag-checkout", self.root, folder, self.out, "--manual",
                                             "--started-by", "mallory"])
            self.assertEqual(code, 1, step)
            self.assertIn("only the Owner (%s) may start a publish by hand; this run was started by mallory" % owner,
                          stderr.getvalue())
        self.assertEqual(os.listdir(self.out), [])

    def test_no_python_to_build_with_is_refused_with_a_clear_reason(self):
        with self.assertRaises(errors.KitError) as caught:
            publish_release.build(self.root, TAG, False, "", load_text(SETTINGS), self.out, self.tested.append, lambda: "")
        self.assertIn("no Python 3.9 to test and build with", str(caught.exception))
        self.assertEqual(self.tested, [])

    def test_the_owners_login_matches_whatever_its_capitals(self):
        self.assertEqual(self.publish(manual=True, started_by="OWNER"), self.built)

    def test_the_publish_step_refuses_build_files_that_do_not_match_each_other_or_are_missing(self):
        self.issue.door_tagged(self.commit, self.built)
        settings = load_text(SETTINGS)
        publish_release.build(self.root, TAG, False, "", settings, self.out, self.tested.append, lambda: sys.executable,
                              self.said.append)
        with open(os.path.join(self.out, "kit.pyz"), "ab") as handle:
            handle.write(b"changed after the build")
        with self.assertRaises(errors.KitError) as caught:
            publish_release.publish(self.root, TAG, False, "", settings, self.issue, REPO, self.releases, self.out)
        self.assertIn("kit.pyz.sha256 from the build job does not name the built kit.pyz", str(caught.exception))
        os.remove(os.path.join(self.out, "kit.pyz"))
        with self.assertRaises(errors.KitError) as caught:
            publish_release.publish(self.root, TAG, False, "", settings, self.issue, REPO, self.releases, self.out)
        self.assertIn("the build job's files are missing", str(caught.exception))
        self.assertEqual(self.releases.calls, [])

    def test_a_release_with_a_checksum_file_but_no_kit_pyz_is_refused_with_a_clear_reason(self):
        self.issue.door_tagged(self.commit, self.built)
        self.releases = FakeReleases({TAG: {"kit.pyz.sha256": b"x  kit.pyz\n"}})
        self.refused("has a kit.pyz.sha256 but no kit.pyz")
        self.assertEqual(self.releases.calls, [])

    def test_a_tag_made_before_the_publish_script_existed_is_published_from_its_own_checkout(self):
        self.assertFalse(os.path.exists(os.path.join(self.root, "scripts", "publish_release.py")))
        self.assertEqual(self.publish(manual=True), self.built)
        self.assertEqual(self.tested, [self.root])

    def test_door_records_that_were_edited_by_someone_else_or_not_from_the_gatekeeper_do_not_count(self):
        self.issue.door_tagged(self.commit, self.built, edited_by="mallory")
        self.issue.door_tagged(self.commit, self.built, gatekeeper="mallory")
        self.issue.door_tagged(self.commit, self.built, requester="mallory")
        self.issue.door_tagged(self.commit, self.built, result_edited_by="mallory")
        self.refused("no record that the Gatekeeper made %s" % TAG)

    def test_a_door_record_for_another_commit_is_refused(self):
        self.issue.door_tagged("c" * 40, self.built)
        self.refused("but the tag points at %s" % self.commit[:12], manual=True)

    def test_an_already_published_kit_pyz_is_never_replaced(self):
        self.issue.door_tagged(self.commit, self.built)
        self.releases = FakeReleases({TAG: {"kit.pyz": b"other bytes"}})
        self.refused("a published kit.pyz is never replaced")
        self.assertEqual(self.releases.calls, [])
        self.assertEqual(self.releases.published[TAG], {"kit.pyz": b"other bytes"})

    def test_a_rerun_with_the_same_kit_pyz_only_adds_what_is_missing(self):
        self.issue.door_tagged(self.commit, self.built)
        self.releases = FakeReleases({TAG: {"kit.pyz": read(os.path.join(self.root, "expected.pyz"))}})
        self.assertEqual(self.publish(), self.built)
        self.assertEqual(self.releases.calls, [("upload", TAG, ["kit.pyz.sha256", "install.sh"])])
        self.publish()
        self.assertEqual(len(self.releases.calls), 1)

    def test_rerun_refuses_a_bad_published_checksum_before_adding_missing_files(self):
        self.issue.door_tagged(self.commit, self.built)
        archive = read(os.path.join(self.root, "expected.pyz"))
        digest = hashlib.sha256(archive).hexdigest().encode()
        for bad in (b"0" * 64 + b"  kit.pyz\n", digest + b"  wrong.pyz\n", b"\xff"):
            with self.subTest(checksum=bad):
                files = {"kit.pyz": archive, "kit.pyz.sha256": bad}
                self.releases = FakeReleases({TAG: dict(files)})
                self.refused("published kit.pyz.sha256")
                self.assertEqual(self.releases.calls, [])
                self.assertEqual(self.releases.published[TAG], files)

    def test_a_release_made_by_hand_without_files_gets_both(self):
        self.issue.door_tagged(self.commit, self.built)
        self.releases = FakeReleases({TAG: {}})
        self.publish()
        self.assertEqual(self.releases.calls, [("upload", TAG, ["kit.pyz", "kit.pyz.sha256", "install.sh"])])

    def test_only_release_n_tags_at_head_are_published(self):
        self.refused("is not a release-N tag", tag="v1.0", manual=True)
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "later")
        self.refused("HEAD is not the commit of %s" % TAG, manual=True)
        self.assertEqual(self.tested, [])


class KitReleaseWorkflowTest(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(harness.ROOT, ".github", "workflows", "kit-release.yml"), encoding="utf-8") as handle:
            self.workflow = handle.read()

    def test_every_action_is_pinned_to_a_commit_sha(self):
        uses = re.findall(r"uses:\s*(\S+)", self.workflow)
        self.assertTrue(uses)
        for action in uses:
            self.assertRegex(action, r"@[0-9a-f]{40}$")

    def test_the_tags_code_runs_only_in_a_job_that_cannot_write(self):
        top, jobs = self.workflow.split("\njobs:\n")
        build_job, publish_job = jobs.split("\n  publish:\n")
        self.assertIn("permissions: {}", top)
        self.assertIn("contents: read", build_job)
        self.assertNotIn("write", build_job)
        self.assertNotIn("GH_TOKEN", build_job)
        self.assertIn("publish_release.py build ", build_job)
        self.assertIn("contents: write", publish_job)
        self.assertIn("publish_release.py publish ", publish_job)
        self.assertNotIn("setup-uv", publish_job)
        self.assertEqual(self.workflow.count("ref: ${{ github.event.repository.default_branch }}"), 2)
        self.assertIn("STARTED_BY: ${{ github.triggering_actor }}", top)


class GhReleasesTest(unittest.TestCase):
    def test_gh_creates_a_release_on_the_existing_tag_and_never_clobbers(self):
        with tempfile.TemporaryDirectory() as folder:
            log, fake = os.path.join(folder, "gh.log"), os.path.join(folder, "gh")
            with open(fake, "w", encoding="utf-8") as handle:
                handle.write('#!/bin/sh\necho "$@" >> %s\n[ "$2" = view ] && { echo "release not found" >&2; exit 1; }\n'
                             'exit 0\n' % log)
            os.chmod(fake, 0o755)
            releases = publish_release.GhReleases(fake)
            self.assertIsNone(releases.assets(TAG))
            releases.create(TAG, ["a/kit.pyz", "a/kit.pyz.sha256"], "notes")
            releases.upload(TAG, ["a/kit.pyz.sha256"])
            lines = read(log).decode().splitlines()
        self.assertEqual(lines[0], "release view %s --json assets" % TAG)
        self.assertEqual(lines[1], "release create %s a/kit.pyz a/kit.pyz.sha256 --verify-tag --title %s --notes notes" % (TAG, TAG))
        self.assertEqual(lines[2], "release upload %s a/kit.pyz.sha256" % TAG)
        self.assertNotIn("--clobber", "\n".join(lines))

    def test_a_failed_view_that_is_not_release_not_found_stops_instead_of_creating(self):
        with tempfile.TemporaryDirectory() as folder:
            fake = os.path.join(folder, "gh")
            with open(fake, "w", encoding="utf-8") as handle:
                handle.write('#!/bin/sh\necho "HTTP 401: Bad credentials" >&2\nexit 1\n')
            os.chmod(fake, 0o755)
            with self.assertRaises(errors.KitError) as caught:
                publish_release.GhReleases(fake).assets(TAG)
        self.assertIn("gh release view failed: HTTP 401", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
