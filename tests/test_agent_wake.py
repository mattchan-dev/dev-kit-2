"""The scheduled watcher wakes an agent when a PR's To fix list gets new items: a new Owner comment on an unchanged
head starts a new session, the same open items never start two, a fresh claim from another host and the session limit
hold it back, and each session runs in a worktree of the PR's branch with a time limit, a log and a claim comment.
Also `kit pr --title` and the Runner's evidence comment when a later check runs no proofs."""
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

from harness import git
from test_doors_review import ReviewBase

from kit import commands, doors, errors, github, preflight, proofs, review, runner, tofix, watch
from kit.settings import Row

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
    def test_only_unticked_unanswered_items_that_are_not_spare_notes(self):
        body = listing([item("aaaaaaaa"), item("bbbbbbbb", answer="won't fix: no"), item("cccccccc", tag="note"),
                        item("dddddddd", tag="blocker"), item("eeeeeeee"),
                        dict(item("ffffffff", tag="note"), spare=tofix.SPARE_TIDIED)], {"eeeeeeee": True})
        self.assertEqual(tofix.open_ids(body), ["aaaaaaaa", "cccccccc", "dddddddd"])
        self.assertEqual(tofix.open_count(body), 3)

    def test_words_in_an_items_own_text_never_decide_what_is_owed(self):
        tricky = dict(item("aaaaaaaa"), text="please keep the _answer: x_ part and the **note** header")
        body = listing([tricky, dict(item("bbbbbbbb", tag="blocker"), text="see — _rejected: old_ in the log")])
        self.assertEqual(tofix.open_ids(body), ["aaaaaaaa", "bbbbbbbb"])

    def test_any_generated_item_text_parses_back_to_what_was_rendered(self):
        rng = random.Random(7)
        pieces = ["_answer:", "**note**", " — _", "_rejected: ", "(", ")", "`", "*", "_", " — **blocks the merge**", "x", " ", "é"]
        for _ in range(300):
            text = "".join(rng.choice(pieces) for _ in range(rng.randint(1, 12))).strip() or "t"
            tag = rng.choice(["owner", "blocker", "should-fix", "note", "check"])
            answer = rng.choice(["", "defer: later", "won't fix: %s" % text, "fixed in abc"])
            spare = rng.choice(["", tofix.SPARE_TIDIED, tofix.SPARE_LIMIT, tofix.SPARE_NO_AGENT]) if tag == "note" else ""
            one = dict(item("abcdef12", tag=tag, answer=answer), text=text, trusted=True, accepted=rng.choice(["", "claude"]), spare=spare)
            ticks = {"abcdef12": rng.random() < 0.3}
            line = [l for l in listing([one], ticks).splitlines() if l.startswith("- [")][0]
            parts = tofix.parse_line(line)
            self.assertEqual((parts["tag"], parts["answer"], parts["accepted"], parts["spare"]),
                             (tag, tofix.plain(answer), one["accepted"], spare), line)
            owed = not spare and not answer and not ticks["abcdef12"]
            self.assertEqual(tofix.open_ids(line), ["abcdef12"] if owed else [], line)


class AnswersKeyTest(unittest.TestCase):
    def test_the_key_follows_ids_and_answers_only(self):
        items = [dict(i, trusted=True) for i in (
            item("aaaaaaaa", tag="blocker", answer="won't fix: public API"), item("bbbbbbbb", tag="should-fix", answer="defer: later"),
            item("cccccccc", tag="owner", answer="won't fix: no"), item("dddddddd", tag="blocker", answer="fixed in abc"))]
        key = runner.answers_key(tofix.settling_pairs(items))
        self.assertTrue(key)
        self.assertEqual(tofix.settling_pairs(items), [("aaaaaaaa", "won't fix: public API"), ("bbbbbbbb", "defer: later")])
        decorated = [dict(items[0], accepted="claude", rejected="why")] + items[1:]
        self.assertEqual(runner.answers_key(tofix.settling_pairs(decorated)), key, "the Runner's own notes on an item")
        self.assertEqual(runner.answers_key(tofix.settling_pairs(list(reversed(items)))), key, "order")
        changed = [dict(items[0], answer="won't fix: other reason")] + items[1:]
        self.assertNotEqual(runner.answers_key(tofix.settling_pairs(changed)), key, "a new answer")
        self.assertEqual(runner.answers_key([]), "")
        curly = [dict(item("eeeeeeee", tag="blocker", answer="won\u2019t fix: typed on a phone"), trusted=True)]
        self.assertEqual(len(tofix.settling_pairs(curly)), 1, "a curly apostrophe still settles")

    def test_an_answer_to_advice_only_findings_starts_no_review(self):
        advice = [item("aaaaaaaa", tag="should-fix", answer="defer: later"), item("bbbbbbbb", tag="blocker", answer="won't fix: no")]
        self.assertEqual(tofix.settling_pairs(advice), [], "advice-only items")
        stored = [{"counts": False, "answered": {"cccccccc": "defer: x"}}]
        self.assertEqual(tofix.settling_pairs([], {"cccccccc": "defer: x"}, stored), [], "an advice-only review's answered ids")
        self.assertEqual(tofix.settling_pairs(advice, release_pin=True),
                         [("aaaaaaaa", "defer: later"), ("bbbbbbbb", "won't fix: no")])
        self.assertEqual(tofix.settling_pairs([], {"cccccccc": "defer: x"}, stored, release_pin=True),
                         [("cccccccc", "defer: x")])
        stored[0]["counts"] = True
        self.assertEqual(tofix.settling_pairs([], {"cccccccc": "defer: x"}, stored), [("cccccccc", "defer: x")])


class ClearingTest(unittest.TestCase):
    def blocker(self, item_id, tool, accepted=""):
        return dict(item(item_id, tag="blocker"), trusted=True, tool=tool, accepted=accepted)

    def test_only_a_tool_whose_own_blockers_are_all_cleared_turns_changes_into_approval(self):
        items = [self.blocker("aaaaaaaa", "claude", accepted="claude"), self.blocker("bbbbbbbb", "codex")]
        self.assertEqual(tofix.blockers_cleared(items, {}), ["claude"])
        self.assertEqual(tofix.blockers_cleared(items, {"bbbbbbbb": True}), ["claude", "codex"])
        self.assertEqual(tofix.blockers_cleared([dict(item("cccccccc", tag="should-fix"), trusted=True, tool="gemini")], {}), [])

    def test_a_tool_that_asked_for_changes_without_a_blocker_still_holds_the_merge(self):
        settings = mock.Mock()
        reviews = [{"tool": "claude", "verdict": "changes", "counts": True}, {"tool": "codex", "verdict": "changes", "counts": True}]
        with mock.patch.object(review, "reviewers", return_value=[types.SimpleNamespace(name="claude", opts={"trusted": "yes"})]), \
                mock.patch.object(review, "counting", return_value=[]), mock.patch.object(review, "current", return_value=reviews), \
                mock.patch.object(review, "owner_only_tools", return_value=1):
            self.assertIn("asked for changes", review.merge_problem(reviews, HEAD, settings, [], None, ["claude"]))
            self.assertEqual(review.merge_problem(reviews, HEAD, settings, [], None, ["claude", "codex"]), "")

    def test_an_override_reason_from_before_the_head_does_not_count(self):
        comments = [{"author": "owner", "body": "owner-override: quota", "created_at": 100.0}]
        self.assertEqual(tofix.owner_override(comments, "owner", since=200.0), "")
        self.assertEqual(tofix.owner_override(comments, "owner", since=50.0), "quota")


class AgreementUnitTest(unittest.TestCase):
    def test_only_the_tool_that_raised_an_item_accepts_or_rejects_its_answer(self):
        record = {"pr_head": HEAD, "base": "b", "results": []}
        claude = {"head": HEAD, "base": "b", "tool": "claude", "counts": True, "verdict": "changes",
                  "findings": [{"tag": "blocker", "text": "rename it"}]}
        items = tofix.collect(record, [claude], [], [], "owner", AGENT)
        found = items[0]["id"]
        answer = {"author": AGENT, "body": "kit answer %s: won't fix: public API" % found, "created_at": 5.0}
        codex = {"head": HEAD, "base": "b", "tool": "codex", "counts": True, "verdict": "approve", "findings": [],
                 "accepted_answers": [found], "answered": {found: "won't fix: public API"}}
        items = tofix.collect(record, [claude, codex], [answer], [], "owner", AGENT)
        self.assertFalse(items[0].get("accepted"), "another tool's ACCEPT does not clear claude's blocker")
        claude_again = dict(claude, accepted_answers=[found], answered={found: "won't fix: public API"})
        items = tofix.collect(record, [claude_again], [answer], [], "owner", AGENT)
        self.assertEqual(items[0].get("accepted"), "claude")
        self.assertEqual(tofix.last_answer_at([answer, {"author": "x", "body": answer["body"], "created_at": 9.0}], AGENT), 5.0)


class QuietTest(ReviewBase):
    def test_a_same_head_re_review_waits_for_the_agent_to_go_quiet(self):
        sb = self.sb
        self.trust_tools()
        self.reviewer_says(session="fresh-19", verdict="changes", note="\\nBLOCKER: rename the helper")
        number = self.pr({"app/util.py": "X = 1\n"}, "Add a helper")
        sb.poll()
        body = sb.fake("x").find_comment("org/app", number, tofix.MARKER)["body"]
        found = [line.split("`")[1] for line in body.splitlines() if "**blocker**" in line][0]
        sb.kit_run(["answer", found, "won't fix: public API"], sb.agent, "agent")
        sb.poll()
        body = sb.fake("x").find_comment("org/app", number, tofix.MARKER)["body"]
        self.assertIn("Round 1 of", body, "an answer a moment ago starts no review yet (option answer-quiet-seconds, 300)")
        self.assertIn("_answer: won't fix: public API_", body)


class ClaimTest(unittest.TestCase):
    def test_any_host_name_reads_back_from_the_claim(self):
        rng = random.Random(3)
        for _ in range(200):
            host = "".join(rng.choice("ab c=.-_é\t>") for _ in range(rng.randint(0, 10)))
            claim = watch.parse_claim(watch.claim_text("working", host, HEAD, ["aaaaaaaa"], at=1000.0))
            self.assertEqual((claim["state"], claim["host"], claim["at"]), ("working", watch.host_token(host), "1000"), host)
            self.assertEqual(watch.host_token(watch.host_token(host)), watch.host_token(host))

    def test_a_rejected_item_reads_as_words_in_the_claim(self):
        text = watch.claim_text("working", "box", HEAD, ["aaaaaaaa:rejected", "bbbbbbbb"], at=1000.0)
        self.assertIn("`aaaaaaaa` (answer rejected), `bbbbbbbb`", text)
        self.assertNotIn(":rejected", text)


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

    def test_each_new_rejection_on_the_same_head_wakes_the_agent_again(self):
        rejected = lambda answer, why: dict(item("aaaaaaaa", tag="blocker", answer=answer), rejected=why)
        gh = FakeGh([pr(1)], {1: listing([rejected("won't fix: no", "it crashes")])})
        self.assertEqual(self.sweep(gh), [1])
        self.assertEqual(self.sweep(gh), [], "the same rejection once")
        gh.lists[1] = listing([rejected("won't fix: the caller checks first", "the caller does not check")])
        self.assertEqual(self.sweep(gh), [1], "a second rejection of a new answer on the same head")
        self.assertIn("`aaaaaaaa` (answer rejected)", watch.claim_text("working", "t", HEAD, self.jobs[-1]["ids"]))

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
        code = self.run_session(gh, 'cat > %s; echo "$KIT_PR $KIT_PR_BRANCH $KIT_PR_HEAD $KIT_REPO $(pwd -P)" >> %s' % (out, out))
        self.assertEqual(code, 0)
        got = read(out)
        self.assertTrue(got.startswith("PR #7 in org/app, branch fix-7, head " + HEAD), got)
        self.assertIn("`aaaaaaaa`", got)
        self.assertIn("7 fix-7 %s org/app %s" % (HEAD, os.path.realpath(self.dir)), got)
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
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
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
        git(["commit", "-q", "--allow-empty", "-m", "unpushed"], path)
        git(["commit", "-q", "--allow-empty", "-m", "three"], self.writer)
        git(["push", "-q", "origin", "HEAD:refs/heads/fix-7"], self.writer)
        with self.assertRaises(OSError):
            watch.worktree_for(self.clone, "fix-7")
        git(["worktree", "remove", "--force", path], self.clone)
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
        self.assertIn("Fix each NOTE in this PR too", line)
        self.assertIn("kit backlog add", line)

    def test_codex_uses_a_linked_worktree_and_a_scoped_permissions_profile(self):
        with mock.patch.object(watch.gitutil, "out", side_effect=["/test clone/.git", "/test clone/.git/worktrees/branch"]):
            argv = watch.codex_argv("/test worktree")
        self.assertEqual(argv[:2], ["codex", "exec"])
        self.assertIn("default_permissions=kit-watch", argv)
        filesystem = next(item for item in argv if item.startswith("permissions.kit-watch.filesystem="))
        for name in ("/test clone/.git", "/test clone/.git/worktrees/branch/config.worktree"):
            self.assertIn('%s="read"' % json.dumps(name), filesystem)
        for directory in ("objects", "refs", "logs", "worktrees/branch"):
            self.assertIn('%s="write"' % json.dumps("/test clone/.git/" + directory), filesystem)
        self.assertIn('permissions.kit-watch.network={enabled=true,domains={"github.com"="allow","api.github.com"="allow"}}', argv)
        self.assertIn("network_proxy", argv)
        self.assertEqual(argv[-1], "-")

    def test_codex_refuses_the_main_clone(self):
        with mock.patch.object(watch.gitutil, "out", return_value="/clone/.git"):
            with self.assertRaisesRegex(errors.KitError, "linked worktree"):
                watch.codex_argv("/clone")

    def test_codex_choice_reaches_the_session_and_installed_timer(self):
        args = types.SimpleNamespace(agent="codex", agent_command=None, allow=[], limit_minutes=60, max_sessions=2)
        with mock.patch.object(commands, "repo_root", return_value="/clone"), \
             mock.patch.object(watch, "which_kit", return_value=["kit"]), \
             mock.patch.object(watch, "kit_words", return_value=["python3", "/path with spaces/kit.pyz"]), \
             mock.patch.object(watch, "system_name", return_value="linux"):
            self.assertEqual(commands.agent_command(args), "python3 '/path with spaces/kit.pyz' watch codex")
            files = commands.watch_plan(args)["files"]
        service = next(text for path, text in files.items() if path.endswith(".service"))
        self.assertIn("kit watch --agent codex --limit-minutes 60 --max-sessions 2", service)

    def test_install_does_not_replace_the_timer_before_codex_is_logged_in(self):
        args = types.SimpleNamespace(agent="codex", dry_run=False)
        with mock.patch.object(commands, "watch_plan", return_value={}), \
             mock.patch.object(commands.subprocess, "run", return_value=types.SimpleNamespace(returncode=1)), \
             mock.patch.object(watch, "apply") as apply:
            with self.assertRaisesRegex(errors.KitError, "codex login"):
                commands.cmd_watch_install(args)
        apply.assert_not_called()

    def test_install_does_not_replace_the_timer_when_codex_is_missing(self):
        args = types.SimpleNamespace(agent="codex", dry_run=False)
        with mock.patch.object(commands, "watch_plan", return_value={}), \
             mock.patch.object(commands.subprocess, "run", side_effect=FileNotFoundError), \
             mock.patch.object(watch, "apply") as apply:
            with self.assertRaisesRegex(errors.KitError, "install Codex"):
                commands.cmd_watch_install(args)
        apply.assert_not_called()

    def test_a_list_with_only_spare_notes_wakes_nobody_and_owed_notes_start_a_session(self):
        folder = tempfile.mkdtemp(prefix="kit-notes-")
        self.addCleanup(shutil.rmtree, folder, True)
        spare = [dict(item(name, tag="note"), spare=tofix.SPARE_TIDIED) for name in ("aaaaaaaa", "bbbbbbbb")]
        gh = FakeGh([pr(1)], {1: listing(spare)})
        self.assertEqual(tofix.open_count(gh.lists[1]), 0)
        self.assertEqual(watch.sweep(gh, "org/app", folder, "agent", "/", lambda job: None, gatekeeper=GATEKEEPER, me="t"), [])
        gh = FakeGh([pr(1)], {1: listing([item("aaaaaaaa", tag="note"), item("bbbbbbbb", tag="note")])})
        self.assertEqual(tofix.open_count(gh.lists[1]), 2)
        started = []
        watch.sweep(gh, "org/app", folder, "agent", "/", started.append, gatekeeper=GATEKEEPER, me="t")
        self.assertEqual(len(started), 1, "a round with only notes is the tidy-up round: the agent fixes them")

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
    revision = dict(base="base", pr_head="tip")

    def test_signed_rerun_replaces_the_old_warning_only_for_the_checked_revision(self):
        ws = mock.Mock()
        ws.show.return_value = None
        ws.tip.return_value = "new"
        body = proofs.with_runner_results("Summary\n", "No Runner results are available for this revision.")
        pr = dict(number=3, head_sha="head", base_sha="lagging", body=body)
        record = dict(pr=3, pr_head="head", base="new", ok=True, certificate="ref", tree="tree")
        with mock.patch.object(runner.marks, "from_git", return_value=runner.marks.Evidence()):
            def packet(result):
                return runner.body_with_marks(ws, pr, result, runner.load_text(""))
            self.assertIn("passed (signed) for head head on base new", packet(record))
            self.assertNotIn("No Runner results", packet(record))
            for change in (dict(base="old"), dict(pr_head="old"), dict(pr=4), dict(ok=False), dict(certificate="")):
                self.assertNotIn("passed (signed)", packet(dict(record, **change)))
        self.assertEqual(pr["body"], body)

    def test_edited_result_links_need_the_same_bot_id_and_complete_history(self):
        gh = github.RealGitHub(None, "runner")
        record = self.revision
        author = dict(login="runner[bot]", node_id="bot-id", type="Bot")
        rest = dict(user=author, node_id="comment", created_at="before", updated_at="after", body="result")
        bot = dict(__typename="Bot", id="bot-id", login="runner")

        def links(editor, more=False):
            edits = [dict(editor=e, editedAt=str(i), diff="result") for i, e in enumerate((bot, editor, bot))]
            node = dict(userContentEdits=dict(nodes=edits, pageInfo=dict(hasNextPage=more)))
            reports = [dict(author=author["login"], id=i, edited=True, body=marker + "\n" + proofs.result_stamp(record))
                       for i, marker in enumerate((runner.STATUS_MARKER, runner.EVIDENCE_MARKER), 3)]
            with mock.patch.object(gh, "_call", side_effect=[rest, dict(data=dict(node=node))] * len(reports)):
                comments = doors.mark_tampered(gh, "org/app", reports)
            return proofs.runner_results("org/app", gh.login, 1, record, comments)

        shown = links(bot)
        self.assertIn("issuecomment-3", shown)
        self.assertIn("issuecomment-4", shown)
        foreign = links(dict(__typename="User", login="someone"))
        self.assertEqual(foreign, "")
        self.observations = ("GitHub fixture, head %s on base %s\nREST %s, GraphQL %s, same Bot ID\n%s\nAfter a foreign edit, links shown: %d"
                             % (record["pr_head"], record["base"], author["login"], bot["login"], shown, foreign.count("issuecomment")))
        for other in (None, dict(bot, id=""), dict(bot, login="runner[bot]", id="other"), dict(bot, __typename="User")):
            self.assertEqual(links(other), "")
        self.assertEqual(links(bot, more=True), "")

    def test_only_current_untampered_runner_comments_are_linked(self):
        record = {"base": "base", "pr_head": "tip", "proofs": [{}]}
        def result(marker, ident):
            return {"author": "runner[bot]", "id": ident, "body": marker + "\ntext\n" + proofs.result_stamp(record)}

        check, proof = result(runner.STATUS_MARKER, 13), result(runner.EVIDENCE_MARKER, 14)
        comments = [check, proof, dict(proof, id=15, author="someone")]
        shown = proofs.runner_results("org/app", "runner", 3, record, comments)
        self.assertIn("/pull/3#issuecomment-13", shown)
        self.assertIn("/pull/3#issuecomment-14", shown)
        self.assertNotIn("issuecomment-15", shown)
        for other in (dict(record, base="later"), dict(record, pr_head="other")):
            self.assertNotIn("issuecomment", proofs.runner_results("org/app", "runner", 3, other, comments))
        self.assertNotIn("issuecomment", proofs.runner_results("org/app", "runner", 3, record, [dict(check, tampered=True)]))
        self.assertEqual(proofs.runner_results("org/app", "runner[bot]", 3, record, [dict(check, author="runner")]), "")
        self.assertNotIn("issuecomment-14", proofs.runner_results("org/app", "runner", 3, dict(record, proofs=[]), comments))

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
        record = {"ok": True, "base": "base", "pr_head": "n" * 40, "results": [], "proofs": []}
        runner.post_comments(gh, "org/app", {"number": 3, "head_sha": "n" * 40}, record, ws=object())
        self.assertIn("No feature proofs ran on head `nnnnnnnnnn`", gh.boxes[runner.EVIDENCE_MARKER])
        gh = Gh()
        del gh.boxes[runner.EVIDENCE_MARKER]
        runner.post_comments(gh, "org/app", {"number": 3, "head_sha": "n" * 40}, record, ws=object())
        self.assertNotIn(runner.EVIDENCE_MARKER, gh.boxes, "no evidence comment is made when there never was one")
        gh = Gh()
        with mock.patch.object(runner, "render_evidence", return_value="new proof"):
            runner.post_comments(gh, "org/app", {"number": 3, "head_sha": "n" * 40}, dict(record, proofs=[{"name": "p"}]))
        self.assertIn("old proof", gh.boxes[runner.EVIDENCE_MARKER], "no workspace is not the same as no proofs")


class NotesTest(unittest.TestCase):
    def test_a_review_has_only_notes_when_it_raised_a_note_and_nothing_else(self):
        def done(*tags):
            return {"tool": "r", "findings": [{"tag": tag, "text": "t"} for tag in tags]}
        self.assertTrue(tofix.only_notes([done("note"), done("note", "note")]))
        self.assertFalse(tofix.only_notes([done("note"), done("should-fix")]), "another row's finding makes it a mixed round")
        self.assertFalse(tofix.only_notes([done("note", "blocker")]))
        self.assertFalse(tofix.only_notes([done()]), "a clean review needs no tidy-up")
        self.assertFalse(tofix.only_notes([]))

    def test_notes_are_owed_until_the_tidy_up_push_the_round_limit_or_on_a_pr_the_agent_did_not_write(self):
        self.assertEqual(tofix.spare_reason("h1", "", 1, 12), "", "owed on a mixed round before any tidy-up round")
        self.assertEqual(tofix.spare_reason("h2", "h2", 2, 12), "", "owed on the tidy-up round itself")
        self.assertEqual(tofix.spare_reason("h3", "h2", 3, 12), tofix.SPARE_TIDIED)
        self.assertEqual(tofix.spare_reason("h9", "h2", 9, 12), tofix.SPARE_TIDIED, "one tidy-up round per PR")
        self.assertEqual(tofix.spare_reason("h1", "", 12, 12), tofix.SPARE_LIMIT)
        self.assertEqual(tofix.spare_reason("h1", "", 1, 12, by_agent=False), tofix.SPARE_NO_AGENT)

    def test_collect_marks_only_notes_spare(self):
        reviews = [{"tool": "r", "head": HEAD, "base": "b", "counts": True, "verdict": "changes",
                    "findings": [{"tag": "note", "text": "tidy"}, {"tag": "should-fix", "text": "rename"}]}]
        record = {"pr_head": HEAD, "base": "b", "results": []}
        owed = tofix.collect(record, reviews, [], [], "owner", "agent")
        self.assertEqual(sorted(i["tag"] for i in tofix.open_for_agent(owed, {})), ["note", "should-fix"])
        spare = tofix.collect(record, reviews, [], [], "owner", "agent", spare=tofix.SPARE_TIDIED)
        self.assertEqual([i["tag"] for i in tofix.open_for_agent(spare, {})], ["should-fix"])
        self.assertIn("**note** (reviewer r): tidy — _not owed: the tidy-up push is done_", listing(spare))


class SummaryTest(unittest.TestCase):
    def test_an_update_without_a_summary_keeps_the_prs_first_line(self):
        from kit import prcmd
        body = prcmd.build_body("First commit subject", "", "session: test:s", [], [], "Wake the agent on new items\n\nsession: test:s\n")
        self.assertTrue(body.startswith("Wake the agent on new items\n"), body)
        body = prcmd.build_body("First commit subject", "New summary", "session: test:s", [], [], "Old\n")
        self.assertTrue(body.startswith("New summary\n"))
        self.assertTrue(prcmd.build_body("First commit subject", "", "session: test:s", [], [], "").startswith("First commit subject\n"))


class RetestTest(unittest.TestCase):
    def test_a_new_tool_version_is_tested_again_and_said(self):
        folder = tempfile.mkdtemp(prefix="kit-retest-")
        self.addCleanup(shutil.rmtree, folder, True)
        row = Row("reviewer", ["claude"], {"run": "claude -p", "version": "claude --version", "trusted": "yes"}, 1, "kit-settings")
        version = ["2.1.0"]

        def run(line, stdin_text, cwd, timeout):
            if line == "claude --version":
                return 0, version[0]
            return 0, '{"session_id": "s-1", "result": "OK"}'

        ws = types.SimpleNamespace(host=types.SimpleNamespace(state_dir=lambda: folder))
        review.save_tested(folder, "claude", review.test_tool(row, run, folder))
        self.assertEqual(runner.retest_if_new_version(ws, row, run, folder, review.load_tested(folder)), "", "same version")
        version[0] = "2.2.0"
        note = runner.retest_if_new_version(ws, row, run, folder, review.load_tested(folder))
        self.assertIn("changed to version 2.2.0", note)
        self.assertIn("it passed", note)
        self.assertTrue(review.is_trusted(row, review.load_tested(folder), "2.2.0")[0])
        untrusted = Row("reviewer", ["claude"], dict(row.opts, trusted="no"), 1, "kit-settings")
        version[0] = "2.3.0"
        self.assertIn("it passed", runner.retest_if_new_version(ws, untrusted, run, folder, review.load_tested(folder)))
        self.assertFalse(review.is_trusted(untrusted, review.load_tested(folder), version[0])[0])


class AgreementSandboxTest(ReviewBase):
    def more_reviewers(self):
        return "option  answer-quiet-seconds  0\noption review-rounds 3\n"

    def to_fix(self, number):
        return self.sb.fake("x").find_comment("org/app", number, tofix.MARKER)["body"]

    def blockers(self, body):
        return [line.split("`")[1] for line in body.splitlines() if "**blocker**" in line]

    def start(self, note):
        self.trust_tools()
        self.reviewer_says(session="fresh-9", note=note, verdict="changes")
        number = self.pr({"app/util.py": "X = 1\n"}, "Add a helper")
        self.sb.poll()
        return number

    def push_again(self, files, message):
        sb = self.sb
        sb.commit(files, message)
        sb.kit_run(["overview", "confirm", "app", "--no-change", "test change"], sb.agent, "agent")
        git(["add", "-A"], sb.agent)
        git(["commit", "-qm", "confirm overview"], sb.agent)
        sb.kit_run(["pr", "--session", "test:session-1"], sb.agent, "agent")
        sb.poll()

    def answer_all(self, number, ids, text):
        for found in ids:
            self.sb.kit_run(["answer", found, text], self.sb.agent, "agent")
        self.sb.poll()

    def test_the_reviewer_accepts_a_wont_fix_and_its_changes_verdict_stops_blocking(self):
        sb = self.sb
        number = self.start("\\nBLOCKER: rename the helper")
        ids = self.blockers(self.to_fix(number))
        self.assertEqual(len(ids), 2, "one per reviewer row")
        self.reviewer_says(session="fresh-10", verdict="changes",
                           note="\\nBLOCKER: rename the helper" + "".join("\\nACCEPT: %s" % i for i in ids))
        self.answer_all(number, ids, "won't fix: the name is part of the public API")
        body = self.to_fix(number)
        self.assertIn("_reviewer accepted (", body)
        packet_history = runner.agent_answers(types.SimpleNamespace(gh=sb.fake("x"), repo="org/app"), number, "agent")
        self.assertIn("won't fix: the name is part of the public API", packet_history, "the reviewer sees the answers")
        self.assertIn("Round 2 of", body, "the re-review of the same head after the answers is a round")
        self.assertEqual(tofix.open_count(body), 0)
        self.reviewer_says(session="fresh-13", verdict="changes", note="\\nBLOCKER: rename the helper")
        sb.poll()
        sb.poll()
        owner = sb.fake("owner")
        listed = owner.find_comment("org/app", number, tofix.MARKER)
        owner.edit_comment(listed["id"], listed["body"].replace("- [ ] `%s`" % ids[0], "- [x] `%s`" % ids[0]))
        sb.poll()
        body = self.to_fix(number)
        self.assertIn("Round 2 of", body, "later polls and an Owner tick add no round")
        self.assertIn("_reviewer accepted (", body, "and no second review that could drop the accept")
        sb.approve(number)
        result = sb.poll()
        self.assertEqual(result.get("merged"), [number], result)

    def test_a_rejected_answer_is_open_for_the_agent_again(self):
        sb = self.sb
        number = self.start("\\nBLOCKER: handle an empty list")
        ids = self.blockers(self.to_fix(number))
        self.reviewer_says(session="fresh-11", verdict="changes",
                           note="\\nBLOCKER: handle an empty list" + "".join("\\nREJECT: %s: it crashes on every call" % i for i in ids))
        self.answer_all(number, ids, "defer: later")
        body = self.to_fix(number)
        self.assertIn("_rejected: it crashes on every call", body)
        self.assertEqual(tofix.open_count(body), 2)
        self.assertTrue(all(":rejected:" in i for i in tofix.open_ids(body)))
        self.assertTrue(any(p.startswith("docs/backlog/") for p in git(["diff", "--name-only", "upstream/main...HEAD"], sb.agent).split()),
                        "a defer files a backlog item on the branch")
        self.assertIn("Round 2 of", body)
        self.reviewer_says(session="fresh-14", verdict="changes", note="\\nBLOCKER: handle an empty list")
        sb.poll()
        sb.poll()
        body = self.to_fix(number)
        self.assertIn("_rejected: it crashes on every call", body, "later polls do not review again and drop the rejection")
        self.assertIn("Round 2 of", body)
        sb.approve(number)
        self.assertEqual(sb.poll().get("merged"), [])
        self.reviewer_says(session="fresh-15", verdict="changes",
                           note="\\nBLOCKER: handle an empty list" + "".join("\\nACCEPT: %s" % i for i in ids))
        self.answer_all(number, ids, "won't fix: empty lists never reach this helper; the caller checks first")
        body = self.to_fix(number)
        self.assertIn("Round 3 of", body, "a new answer to a rejected item is reviewed again")
        self.assertNotIn("_rejected:", body, "the rejection was for the old answer")
        self.assertIn("_reviewer accepted (", body, self.review_comment(number))
        self.assertEqual(tofix.open_count(body), 0)

    def test_an_accept_that_drops_the_finding_starts_no_further_review(self):
        sb = self.sb
        number = self.start("\\nBLOCKER: rename the helper")
        ids = self.blockers(self.to_fix(number))
        self.reviewer_says(session="fresh-20", verdict="approve", note="".join("\\nACCEPT: %s" % i for i in ids))
        self.answer_all(number, ids, "won't fix: the name is part of the public API")
        self.assertEqual(self.blockers(self.to_fix(number)), [], "the reviewer accepted and raised nothing")
        self.reviewer_says(session="fresh-21", verdict="changes", note="\\nNOTE: a second look")
        sb.poll()
        sb.poll()
        body = self.to_fix(number)
        self.assertNotIn("a second look", body, "no review ran again once the finding was gone")
        self.assertIn("Round 2 of", body)

    def test_a_loop_stopped_on_a_rejected_answer_reviews_no_more(self):
        sb = self.sb
        number = self.start("\\nBLOCKER: handle an empty list")
        ids = self.blockers(self.to_fix(number))
        for session, text in (("fresh-16", "defer: later"), ("fresh-17", "won't fix: not reachable")):
            self.reviewer_says(session=session, verdict="changes",
                               note="\\nBLOCKER: handle an empty list" + "".join("\\nREJECT: %s: still crashes" % i for i in ids))
            self.answer_all(number, ids, text)
        body = self.to_fix(number)
        self.assertIn("Round 3 of 3", body)
        self.assertIn("Round limit reached", body)
        self.assertIn("_rejected: still crashes", body)
        self.reviewer_says(session="fresh-18", verdict="changes", note="\\nBLOCKER: handle an empty list")
        sb.poll()
        sb.poll()
        self.assertIn("_rejected: still crashes", self.to_fix(number), "no review runs after the loop stopped")

    def test_the_owner_overrides_the_whole_review_for_one_head_with_a_reason(self):
        sb = self.sb
        number = self.start("")
        sb.approve(number)
        self.assertEqual(sb.poll().get("merged"), [], "a trusted changes verdict blocks")
        gh = sb.fake("owner")
        box = gh.find_comment("org/app", number, preflight.SIGN_OFF_MARKER)
        line = runner.override_line(gh.get_pr("org/app", number)["head_sha"])
        self.assertIn("- [ ] " + line, box["body"])
        gh.edit_comment(box["id"], box["body"].replace("- [ ] " + line, "- [x] " + line))
        self.assertEqual(sb.poll().get("merged"), [], "the tick alone is not enough: the Owner gives a reason")
        gh.add_comment("org/app", number, "owner-override: the reviewer is out of quota today")
        result = sb.poll()
        self.assertEqual(result.get("merged"), [number], result)
        self.assertNotIn("out of quota", self.to_fix(number), "the override reason is not a To fix item")
        said = [c["body"] for c in sb.fake("x").list_comments("org/app", number) if "peer review override" in c["body"]]
        self.assertTrue(said and "out of quota" in said[0], said)

    def test_notes_are_fixed_in_one_tidy_up_push_and_nothing_files_them_after_the_merge(self):
        sb = self.sb
        self.trust_tools()
        self.reviewer_says(session="fresh-12", verdict="approve", note="\\nNOTE: the helper could use a clearer name")
        number = self.pr({"app/util.py": "X = 1\n"}, "Add a helper")
        sb.poll()
        body = self.to_fix(number)
        self.assertEqual(tofix.open_count(body), 2, "a round with only notes still owes them: one per reviewer row")
        self.assertNotIn("_not owed", body)
        self.reviewer_says(session="fresh-22", verdict="approve", note="\\nNOTE: the new name could be shorter")
        self.push_again({"app/util.py": "HELPER = 1\n"}, "Give the helper a clearer name")
        body = self.to_fix(number)
        self.assertIn("the new name could be shorter — _not owed: the tidy-up push is done_", body)
        self.assertEqual(tofix.open_count(body), 0, "notes on the tidy-up push are shown and wake nobody")
        self.assertEqual(tofix.open_ids(body), [])
        sb.approve(number)
        self.assertEqual(sb.poll().get("merged"), [number])
        out = sb.kit_run(["runner", "nightly", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]").stdout
        result = json.loads([l for l in out.splitlines() if l.startswith("{")][-1])
        self.assertNotIn("notes_pr", result)
        self.assertEqual([p["title"] for p in sb.fake("x").list_open_prs("org/app") if "note" in p["title"].lower()], [],
                         "no PR files leftover notes")

    def test_a_blocker_on_the_tidy_up_push_keeps_the_loop_going_and_its_notes_stay_spare(self):
        sb = self.sb
        self.trust_tools()
        self.reviewer_says(session="fresh-23", verdict="approve", note="\\nNOTE: the helper could use a clearer name")
        number = self.pr({"app/util.py": "X = 1\n"}, "Add a helper")
        sb.poll()
        self.reviewer_says(session="fresh-24", verdict="changes", note="\\nBLOCKER: the rename broke the import\\nNOTE: add a docstring")
        self.push_again({"app/util.py": "HELPER = 1\n"}, "Give the helper a clearer name")
        body = self.to_fix(number)
        self.assertEqual(tofix.open_count(body), 2, "the blocker from each row is owed; the notes are not")
        self.assertEqual(len([l for l in body.splitlines() if "add a docstring — _not owed: the tidy-up push is done_" in l]), 2)

if __name__ == "__main__":
    unittest.main()
