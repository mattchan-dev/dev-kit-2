"""The scheduled watcher wakes an agent when a PR's To fix list gets new items: a new Owner comment on an unchanged
head starts a new session, the same open items never start two, a fresh claim from another host and the session limit
hold it back, and each session runs in a worktree of the PR's branch with a time limit, a log and a claim comment.
Also `kit pr --title` and the Runner's evidence comment when a later check runs no proofs."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from harness import git

from kit import runner, tofix, watch

AGENT, GATEKEEPER = "agent", "kit-gatekeeper"
HEAD = "h" * 40


def item(item_id, tag="owner", answer=""):
    return {"id": item_id, "tag": tag, "raised": "Owner comment", "text": "t", "answer": answer}


def listing(items, ticks=None, head=HEAD, round_number=1, limit=12, stopped=False):
    return tofix.render(items, ticks or {}, head, round_number, limit, stopped)


class FakeGh:
    login = AGENT

    def __init__(self, prs, lists):
        self.prs, self.lists, self.claims, self.posted = prs, lists, {}, []

    def list_open_prs(self, repo):
        return self.prs

    def find_comment(self, repo, number, marker, author=None):
        if marker == tofix.MARKER:
            body = self.lists.get(number)
            return {"id": 1, "author": "kit-gatekeeper[bot]", "body": body} if body and author == GATEKEEPER else None
        body = self.claims.get(number)
        return {"id": 2, "author": AGENT, "body": body} if body else None

    def upsert_comment(self, repo, number, marker, body):
        self.claims[number] = body
        self.posted.append(body)
        return 2


def read(path):
    with open(path) as handle:
        return handle.read()


def pr(number, head=HEAD, author=AGENT):
    return {"number": number, "author": author, "head_sha": head, "head_ref": "fix-%d" % number}


class OpenIdsTest(unittest.TestCase):
    def test_only_unticked_unanswered_items_that_are_not_notes(self):
        body = listing([item("aaaaaaaa"), item("bbbbbbbb", answer="won't fix: no"), item("cccccccc", tag="note"),
                        item("dddddddd", tag="blocker"), item("eeeeeeee")], {"eeeeeeee": True})
        self.assertEqual(tofix.open_ids(body), ["aaaaaaaa", "dddddddd"])


class SweepTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="kit-wake-")
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.jobs = []

    def sweep(self, gh, **kw):
        return watch.sweep(gh, "org/app", self.folder, "agent", "/", lambda job: self.jobs.append(job), gatekeeper=GATEKEEPER,
                           me="thinkpad", **kw)

    def test_a_new_owner_comment_on_the_same_head_starts_a_new_session_and_the_same_items_never_twice(self):
        gh = FakeGh([pr(1)], {1: listing([item("aaaaaaaa")])})
        self.assertEqual(self.sweep(gh), [1])
        self.assertEqual(self.sweep(gh), [], "same head, same open items")
        gh.lists[1] = listing([item("aaaaaaaa", answer="fixed in abc"), item("bbbbbbbb")])
        self.assertEqual(self.sweep(gh), [1], "the Owner commented again on the certified head")
        job = self.jobs[-1]
        self.assertEqual((job["number"], job["branch"], job["head"], job["ids"]), (1, "fix-1", HEAD, ["bbbbbbbb"]))
        self.assertIn("`bbbbbbbb`", job["body"])

    def test_a_stopped_loop_and_an_empty_list_start_nothing(self):
        gh = FakeGh([pr(1), pr(2)], {1: listing([item("aaaaaaaa")], round_number=12, stopped=True), 2: listing([])})
        self.assertEqual(self.sweep(gh), [])

    def test_a_fresh_claim_from_another_host_holds_it_back_and_a_stale_or_own_claim_does_not(self):
        gh = FakeGh([pr(1)], {1: listing([item("aaaaaaaa")])})
        gh.claims[1] = watch.claim_text("working", "mac", HEAD, ["aaaaaaaa"])
        self.assertEqual(self.sweep(gh), [])
        gh.claims[1] = watch.claim_text("working", "mac", HEAD, ["aaaaaaaa"], at=time.time() - 7200)
        self.assertEqual(self.sweep(gh), [1])
        gh.lists[1] = listing([item("bbbbbbbb")])
        gh.claims[1] = watch.claim_text("working", "thinkpad", HEAD, ["aaaaaaaa"])
        self.assertEqual(self.sweep(gh), [1], "this host's own claim is tracked by its session file instead")
        gh.lists[1] = listing([item("cccccccc")])
        gh.claims[1] = watch.claim_text("done", "mac", HEAD, ["aaaaaaaa"])
        self.assertEqual(self.sweep(gh), [1], "a finished claim holds nothing back")

    def test_at_most_max_sessions_run_at_once_and_one_per_pr(self):
        gh = FakeGh([pr(1), pr(2), pr(3)], {n: listing([item("aaaaaaa%d" % n)]) for n in (1, 2, 3)})
        started = watch.sweep(gh, "org/app", self.folder, "agent", "/", lambda job: os.getpid(), gatekeeper=GATEKEEPER, me="t",
                              max_sessions=2)
        self.assertEqual(started, [1, 2])
        self.assertEqual(watch.live_sessions(self.folder, 3600), [1, 2])
        gh.lists[1] = listing([item("bbbbbbbb")])
        self.assertEqual(watch.sweep(gh, "org/app", self.folder, "agent", "/", lambda job: os.getpid(), gatekeeper=GATEKEEPER, me="t",
                                     max_sessions=3), [3], "PR 1 still has a live session")
        self.assertIn("live sessions: #1, #2, #3", watch.status(self.folder))


class SessionTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="kit-session-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.input = os.path.join(self.dir, "list.md")
        with open(self.input, "w") as handle:
            handle.write(listing([item("aaaaaaaa")]))

    def run_session(self, gh, command, limit_s=30):
        return watch.run_session(gh, number=7, head=HEAD, branch="fix-7", repo="org/app", worktree=self.dir, input_path=self.input,
                                 log=os.path.join(self.dir, "run.log"), limit_s=limit_s, host="thinkpad", ids=["aaaaaaaa"],
                                 command=command, folder=self.dir)

    def test_the_session_gets_the_pr_and_the_list_claims_the_pr_and_says_how_it_ended(self):
        gh = FakeGh([], {})
        out = os.path.join(self.dir, "got")
        code = self.run_session(gh, 'cat > %s; echo "$KIT_PR $KIT_PR_BRANCH $KIT_PR_HEAD $KIT_REPO $(pwd)" >> %s' % (out, out))
        self.assertEqual(code, 0)
        got = read(out)
        self.assertTrue(got.startswith("PR #7 in org/app, branch fix-7, head " + HEAD), got)
        self.assertIn("`aaaaaaaa`", got)
        self.assertIn("7 fix-7 %s org/app %s" % (HEAD, os.path.realpath(self.dir)), got.replace(self.dir, os.path.realpath(self.dir)))
        self.assertEqual([watch.parse_claim(b)["state"] for b in gh.posted], ["working", "done"])
        self.assertIn("Exit 0", gh.posted[-1])
        self.assertFalse(os.path.exists(watch.session_path(self.dir, 7)))

    def test_a_session_past_its_limit_is_stopped(self):
        gh = FakeGh([], {})
        began = time.time()
        self.assertEqual(self.run_session(gh, "sleep 30", limit_s=1), 124)
        self.assertLess(time.time() - began, 20)
        self.assertEqual(watch.parse_claim(gh.posted[-1])["state"], "stopped")
        self.assertIn("Stopped at the", read(os.path.join(self.dir, "run.log")))

    def test_a_claim_that_cannot_be_posted_does_not_stop_the_work(self):
        class Broken(FakeGh):
            def upsert_comment(self, *a):
                raise OSError("offline")
        self.assertEqual(self.run_session(Broken([], {}), "true"), 0)
        self.assertIn("could not post the claim comment", read(os.path.join(self.dir, "run.log")))


class WorktreeTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="kit-wt-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        os.environ.update(env)
        self.origin = os.path.join(self.dir, "origin.git")
        git(["init", "-q", "--bare", "-b", "main", self.origin], self.dir)
        self.writer = os.path.join(self.dir, "writer")
        git(["clone", "-q", self.origin, self.writer], self.dir)
        git(["commit", "-q", "--allow-empty", "-m", "one"], self.writer)
        git(["push", "-q", "origin", "HEAD:main", "HEAD:refs/heads/fix-7"], self.writer)
        self.clone = os.path.join(self.dir, "app")
        git(["clone", "-q", self.origin, self.clone], self.dir)

    def test_a_worktree_of_the_branch_is_made_then_fast_forwarded_never_the_main_clone(self):
        path = watch.worktree_for(self.clone, "fix-7")
        self.assertEqual(os.path.basename(path), "app-pr-fix-7")
        self.assertEqual(git(["rev-parse", "--abbrev-ref", "HEAD"], path), "fix-7")
        git(["commit", "-q", "--allow-empty", "-m", "two"], self.writer)
        git(["push", "-q", "origin", "HEAD:refs/heads/fix-7"], self.writer)
        self.assertEqual(watch.worktree_for(self.clone, "fix-7"), path)
        self.assertEqual(git(["log", "-1", "--format=%s"], path), "two")
        git(["worktree", "remove", path], self.clone)
        git(["checkout", "-q", "fix-7"], self.clone)
        with self.assertRaises(OSError):
            watch.worktree_for(self.clone, "fix-7")


class CommandAndScheduleTest(unittest.TestCase):
    def test_claude_runs_with_an_allowlist_never_with_every_permission_skipped(self):
        line = watch.claude_command(["Bash(make:*)"])
        self.assertIn("--allowedTools", line)
        self.assertIn("Bash(make:*)", line)
        self.assertNotIn("dangerously", line)
        self.assertIn("kit pr --summary", line)

    def test_linux_gets_a_systemd_user_timer_and_macos_a_launchd_agent(self):
        home = tempfile.mkdtemp(prefix="kit-home-")
        self.addCleanup(shutil.rmtree, home, True)
        plan = watch.schedule("linux", home, "/srv/app", ["kit", "watch", "--agent", "claude"])
        service = plan["files"][os.path.join(home, ".config/systemd/user/kit-watch.service")]
        self.assertIn('ExecStart=/bin/bash -lc "cd /srv/app && kit watch --agent claude"', service)
        self.assertIn("OnUnitActiveSec=120s", plan["files"][os.path.join(home, ".config/systemd/user/kit-watch.timer")])
        self.assertIn("enable-linger", plan["hints"][0])
        ran = []
        done = watch.apply(plan, "install", lambda argv: ran.append(argv) or 0)
        self.assertTrue(os.path.exists(os.path.join(home, ".config/systemd/user/kit-watch.timer")))
        self.assertEqual(ran[-1], ["systemctl", "--user", "enable", "--now", "kit-watch.timer"])
        self.assertEqual(len(done), 4)
        watch.apply(plan, "uninstall", lambda argv: ran.append(argv) or 0)
        self.assertFalse(os.path.exists(os.path.join(home, ".config/systemd/user/kit-watch.timer")))
        mac = watch.schedule("macos", home, "/Users/me/app", ["kit", "watch"])
        plist = list(mac["files"].values())[0]
        self.assertIn("<integer>120</integer>", plist)
        self.assertIn("cd /Users/me/app &amp;&amp; kit watch", plist)


class EvidenceTest(unittest.TestCase):
    def test_a_later_check_with_no_proofs_replaces_the_old_evidence(self):
        class Gh:
            login = "kit-gatekeeper[bot]"

            def __init__(self):
                self.boxes = {runner.EVIDENCE_MARKER: runner.EVIDENCE_MARKER + "\nold proof"}

            def find_comment(self, repo, number, marker, author=None):
                return {"id": 1, "author": self.login, "body": self.boxes[marker]} if marker in self.boxes else None

            def upsert_comment(self, repo, number, marker, body):
                self.boxes[marker] = body

        status = mock.patch.object(runner, "render_status", return_value=runner.STATUS_MARKER + "\nstatus")
        status.start()
        self.addCleanup(status.stop)
        gh = Gh()
        runner.post_comments(gh, "org/app", {"number": 3, "head_sha": "n" * 40}, {"ok": True, "results": [], "proofs": []}, ws=object())
        self.assertIn("No feature proofs ran on head `nnnnnnnnnn`", gh.boxes[runner.EVIDENCE_MARKER])
        gh = Gh()
        del gh.boxes[runner.EVIDENCE_MARKER]
        runner.post_comments(gh, "org/app", {"number": 3, "head_sha": "n" * 40}, {"ok": True, "results": [], "proofs": []}, ws=object())
        self.assertNotIn(runner.EVIDENCE_MARKER, gh.boxes, "no evidence comment is made when there never was one")


if __name__ == "__main__":
    unittest.main()
