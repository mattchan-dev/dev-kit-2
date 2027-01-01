"""Release 4 "done when": a nightly run, a release run and a maintenance bot each produce a PR or a report and merge
nothing; auto-merge stays off for a project that fails any one of its four conditions and turns on when all four are
met. Plus stats in refs/kit/status."""
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from harness import SandboxTest, git
from test_doors_review import FAKE_REVIEWER
from test_new_feature_proof import GREET, MAIN_ROWS

from kit import automation, dashboard, errors, host, preflight, runner, scheduled
from kit.settings import load_text

FEATURES = ('feature "greets the user"  proof="python3 app/main.py | grep -q hello"  required=yes\n'
            'feature "shows the about page"  proof="test -f app/about.txt"\n'
            'maintenance  refresh  run="mkdir -p data && echo refreshed > data/refresh.txt"  every=daily  title="refresh data"\n')
GLOSSARY = "# Glossary\n\n- **greets the user**: says hello.\n- **shows the about page**: about text.\n"


TRUSTED = 'reviewer  test  run="sh x.sh"  trusted=yes\n'


def read_state(sb):
    with open(sb.state) as handle:
        return json.load(handle)


def seed_streak(sb, count, host="wsl-a"):
    """Start the Gatekeeper's state with `count` certified merges, so a test needs one real merge to reach the floor of 5."""
    folder = os.path.join(sb.dir, "hosts", host, "state", "org_app")
    os.makedirs(folder, exist_ok=True)
    now = time.time()
    with open(os.path.join(folder, "state.json"), "w") as handle:
        json.dump({"verdicts": {}, "reverted": [], "reported": [],
                   "merges": [{"pr": 900 + i, "at": now - 1000 + i, "opened": now - 2000} for i in range(count)]}, handle)


class ScheduledRunsTest(SandboxTest):
    extra_settings = FEATURES
    extra_files = {"docs/GLOSSARY.md": GLOSSARY}

    def gk(self, *args):
        out = self.sb.kit_run(list(args) + ["--repo", "org/app"], self.sb.dir, "kit-gatekeeper[bot]").stdout
        return json.loads([l for l in out.splitlines() if l.startswith("{")][-1])

    def test_nightly_release_run_and_maintenance_bot_each_open_a_pr_or_report_and_merge_nothing(self):
        sb = self.sb
        tip = sb.main_tip()
        gh = sb.fake("x")
        printed = sb.kit_run(["runner", "nightly", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]").stdout
        nightly = json.loads([l for l in printed.splitlines() if l.startswith("{")][-1])
        self.assertTrue(nightly["pr"] or nightly["report"], nightly)
        self.assertIn("hotspots: ", nightly["line"])
        self.assertIn("# Hotspots: parsers, text round trips and state machines", printed)
        self.assertNotIn("details", nightly, "the report prints once, not again in the JSON line")
        if nightly["pr"]:
            pr = gh.get_pr("org/app", nightly["pr"])
            self.assertEqual(pr["title"], "Nightly: flaky list in STATUS")
            self.assertIn("checks that sometimes fail", pr["body"])
            self.assertIn("session: kit:" + pr["head_sha"], pr["body"])
            self.assertEqual(preflight.check_body(pr["body"], [h for h, _ in preflight.HABITS]), [])
        release = self.gk("runner", "release-run")
        self.assertEqual(release["broken"], ["shows the about page"])
        issue = [i for i in read_state(sb)["issues"] if i["number"] == release["report"]][0]
        self.assertIn("shows the about page: **FAILS**", issue["body"])
        self.assertIn("kit test-drive --feature 'shows the about page'", issue["body"])
        bot = self.gk("runner", "maintenance", "--now")
        self.assertTrue(bot["pr"], bot)
        bot_pr = gh.get_pr("org/app", bot["pr"])
        self.assertEqual(bot_pr["title"], "refresh: refresh data")
        self.assertTrue(bot_pr["body"].startswith("## ELI10\n"))
        self.assertIn("refresh data changed 1 file.", bot_pr["body"])
        self.assertEqual(git(["show", "kit/bot-refresh:data/refresh.txt"], sb.base), "refreshed")
        out = sb.kit_run(["runner", "maintenance", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]").stdout
        self.assertIn("no maintenance bot due", out)
        self.assertEqual(sb.main_tip(), tip, "scheduled runs merge nothing")

    def test_a_nightly_on_a_healthy_main_passes_and_reports_nothing(self):
        nightly = self.gk("runner", "nightly")
        self.assertEqual((nightly["ok"], nightly["report"]), (True, None), nightly)
        self.assertTrue(self.gk("runner", "nightly")["ok"], "the advisory about page failed, so retry")

    def test_a_failing_nightly_is_reported(self):
        sb = self.sb
        git(["pull", "-q", "origin", "main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
        with open(os.path.join(sb.owner, "kit-settings"), encoding="utf-8") as handle:
            policy = handle.read()
        passing = "".join('feature "earlier %d" proof="true" required=yes\n' % n for n in range(6))
        sb.write(sb.owner, "kit-settings", passing + policy)
        sb.write(sb.owner, "docs/GLOSSARY.md", GLOSSARY + "".join("- earlier %d\n" % n for n in range(6)))
        sb.write(sb.owner, "app/main.py", "print('bye')\n")
        git(["commit", "-qam", "owner-override: try something"], sb.owner)
        git(["push", "-q", "origin", "HEAD:main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
        nightly = self.gk("runner", "nightly")
        self.assertFalse(nightly["ok"])
        issue = [i for i in read_state(sb)["issues"] if i["number"] == nightly["report"]][0]
        self.assertIn("proofs", issue["body"])
        self.assertIn('feature "greets the user": FAILS', issue["body"])
        self.assertNotIn('feature "earlier', issue["body"])
        with open(os.path.join(sb.dir, "hosts", "wsl-a", "state", "org_app", "state.json")) as handle:
            history = json.load(handle)["proof_history"]
        self.assertEqual([row["ok"] for row in history[:7]], [True] * 6 + [False])
        rows = ["%s: %s" % (row["feature"], "passed" if row["ok"] else "failed") for row in history[:7]]
        self.observations = "\n".join(["$ kit runner nightly --repo org/app", *rows, nightly["line"], issue["body"]])
        self.assertFalse(self.gk("runner", "nightly")["ok"])


class QuietProjectTest(SandboxTest):
    extra_settings = FEATURES.splitlines()[0] + "\n"
    extra_files = {"docs/GLOSSARY.md": GLOSSARY}

    def test_only_the_repeated_nightly_skips(self):
        def run(*args):
            out = self.sb.kit_run(["runner", *args, "--repo", "org/app"], self.sb.dir, "kit-gatekeeper[bot]").stdout
            return json.loads([line for line in out.splitlines() if line.startswith("{")][-1])
        self.assertTrue(run("nightly")["ok"])
        quiet = run("nightly")
        self.assertTrue(quiet["skipped"])
        self.assertNotIn("ok", quiet)
        self.assertIn("1 of 1 features work", run("release-run")["line"])
        self.assertTrue(run("nightly", "--now")["ok"])

    def test_interrupted_manual_run_excludes_an_overlap_and_invalidates_the_previous_pass(self):
        gatekeeper = "kit-gatekeeper[bot]"
        with mock.patch.dict(os.environ, self.sb.env(gatekeeper), clear=True):
            ws = runner.Workspace("org/app", self.sb.fake(gatekeeper), host.load())
            ws.fetch()
            settings = ws.settings_at(ws.tip())
            self.assertTrue(scheduled.nightly(ws, settings, None)["ok"])
            self.assertTrue(scheduled.nightly(ws, settings, None)["skipped"])

            def interrupt_manual_run(*args):
                suite.side_effect = None
                with self.assertRaisesRegex(errors.KitError, "already running"):
                    scheduled.nightly(ws, settings, None)
                raise InterruptedError

            with mock.patch.object(scheduled, "run_level_as_runner", side_effect=interrupt_manual_run, return_value=([], [], {})) as suite:
                with self.assertRaises(InterruptedError):
                    scheduled.nightly(ws, settings, None, force=True)
            self.assertTrue(scheduled.nightly(ws, settings, None)["ok"])
            self.assertTrue(scheduled.nightly(ws, settings, None)["skipped"])


class NightlyScheduleTest(unittest.TestCase):
    def test_a_quiet_week_missed_run_clock_rollback_and_missing_history(self):
        previous = {"inputs": "same", "day": 100}
        for day, due in ((99, True), (106, False), (107, True), (112, True)):
            self.assertEqual(scheduled.nightly_due(previous, "same", day), due)
        self.assertTrue(scheduled.nightly_due({}, "same", 101))
        self.assertTrue(scheduled.nightly_due(previous, "changed", 101))
        self.assertTrue(scheduled.nightly_due(previous, "", 101))

    def test_tool_change_in_a_proof_and_checks_with_untracked_dependencies(self):
        with tempfile.TemporaryDirectory() as folder:
            tool = os.path.join(folder, "example-tool")
            settings = load_text('feature example proof="%s test"\n' % tool)
            initial = scheduled.nightly_inputs("tip", settings, None)
            self.assertNotEqual(initial, scheduled.nightly_inputs("other tip", settings, None))
            with open(tool, "w") as handle:
                handle.write("version two")
            os.chmod(tool, 0o755)
            self.assertNotEqual(initial, scheduled.nightly_inputs("tip", settings, None))
        unstable = load_text('check external run="true" cache=no\n')
        self.assertFalse(scheduled.nightly_inputs("tip", unstable, None))


class HungMaintenanceBotTest(SandboxTest):
    extra_settings = 'maintenance  stuck  run="sleep 60 & sleep 60"  every=daily  timeout=2\n'

    def test_a_bot_past_its_timeout_is_stopped_and_reported(self):
        sb = self.sb
        tip = sb.main_tip()
        started = time.time()
        squat = sb.fake("mallory").open_issue("org/app", "kit maintenance bot stuck failed", "an outsider's issue with the same title")
        out = sb.kit_run(["runner", "maintenance", "--repo", "org/app", "--now"], sb.dir, "kit-gatekeeper[bot]").stdout
        self.assertLess(time.time() - started, 30, "the bot's process group was stopped at timeout=")
        bot = json.loads([l for l in out.splitlines() if l.startswith("{")][-1])
        self.assertIn("FAILED", bot["line"])
        self.assertNotEqual(bot["report"], squat, "a report never goes into an issue an outsider opened")
        issue = [i for i in read_state(sb)["issues"] if i["number"] == bot["report"]][0]
        self.assertIn("timeout=2s", issue["body"])
        self.assertEqual(sb.main_tip(), tip)


class AutoMergeTest(SandboxTest):
    """A skipped habit still waits for the Owner unless a trusted reviewer accepts it, so auto-merge in practice needs
    peer review set up; the sandbox has one trusted fake reviewer."""

    def setUp(self):
        self.tool = tempfile.mktemp(prefix="kit-fake-reviewer-", suffix=".sh")
        with open(self.tool, "w") as handle:
            handle.write(FAKE_REVIEWER)
        self.extra_settings = ('option   auto-merge  on\noption   auto-merge-min-prs  5\n'
                               'reviewer  test  run="sh %s"  session=json:session_id  trusted=yes\n' % self.tool)
        self.extra_settings += MAIN_ROWS + 'maintenance refresh run="echo ready > refresh.txt" every=daily\n'
        self.extra_files = {"tests/proofs/greet.sh": GREET, "docs/GLOSSARY.md": "# Glossary\n\n- **greets the user**: prints hello.\n"}
        super().setUp()
        seed_streak(self.sb, 4)
        self.sb.kit_run(["peer-review", "--test", "test", "--repo", "org/app"], self.sb.dir, "kit-gatekeeper[bot]")

    def tearDown(self):
        os.unlink(self.tool)
        super().tearDown()

    def pr(self, name, files):
        """Each PR fixes the one feature and names it, so no habit is skipped and nothing waits for the Owner."""
        self.sb.branch(name)
        self.sb.commit(files, "Change " + name)
        marks = ['%s: applied: feature "greets the user"' % h if h == preflight.FEATURE_PROOF else "%s: applied" % h
                 for h, _ in preflight.HABITS if not h.startswith("Peer review")]
        return self.sb.open_pr("Change " + name, marks=marks)

    def test_a_scheduled_pr_can_finish_review_and_merge_after_approval(self):
        sb = self.sb
        result = sb.kit_run(["runner", "maintenance", "--repo", "org/app", "--now"], sb.dir, "kit-gatekeeper[bot]")
        number = json.loads(result.stdout.splitlines()[-1])["pr"]
        pr = sb.fake("x").get_pr("org/app", number)
        self.assertIn("session: kit:" + pr["head_sha"], pr["body"])
        self.assertNotIn(number, sb.poll()["merged"])
        sb.approve(number)
        self.assertIn(number, sb.poll()["merged"])

    def test_auto_merge_turns_on_only_when_all_four_conditions_hold(self):
        sb = self.sb
        first = self.pr("one", {"app/one.py": "A = 1\n"})
        result = sb.poll()
        self.assertFalse(result["auto_merge"], "no audit yet and no certified PRs yet")
        self.assertNotIn(first, result["merged"])
        sb.kit_run(["audit", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]")
        self.assertFalse(sb.poll()["auto_merge"], "audit clean, but no certified PR merged yet")
        sb.approve(first)
        self.assertIn(first, sb.poll()["merged"])
        second = self.pr("two", {"app/two.py": "B = 2\n"})
        result = sb.poll()
        self.assertTrue(result["auto_merge"], result)
        self.assertIn(second, result["merged"], result)
        outsider = sb.fake("mallory")
        fake_issue = outsider.open_issue("org/app", "kit: door requests", "")
        outsider.add_comment("org/app", fake_issue, "kit door used 0123456789ab")
        gh = sb.fake("agent")
        issue = gh.find_issue("org/app", "kit: door requests", ["agent", "owner"]) or gh.open_issue("org/app", "kit: door requests", "")
        self.assertNotEqual(issue, fake_issue)
        outsider.add_comment("org/app", issue, "kit door used 0123456789ab")
        self.assertTrue(sb.poll()["auto_merge"], "an outsider's doors issue or `kit door used` line counts for nothing")
        gh.add_comment("org/app", issue, "kit door used 0123456789ab")
        third = self.pr("three", {"app/three.py": "C = 3\n"})
        result = sb.poll()
        self.assertFalse(result["auto_merge"], "a one-way door was used without the Owner's yes")
        self.assertNotIn(third, result["merged"])

    def test_passing_without_a_user_flow_still_needs_owner_sign_off(self):
        sb = self.sb
        sb.kit_run(["audit", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]")
        first = self.pr("one", {"app/one.py": "A = 1\n"})
        sb.poll()
        sb.approve(first)
        self.assertIn(first, sb.poll()["merged"])
        number = self.pr("missing", {"tests/proofs/greet.sh": "true\n"})
        result = sb.poll()
        self.assertTrue(result["auto_merge"], result)
        self.assertNotIn(number, result["merged"])
        self.assertIn("no complete proof record", json.dumps(result["waiting"]))

    def test_a_claim_with_no_observations_stays_open_for_the_owner(self):
        sb = self.sb
        sb.kit_run(["audit", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]")
        first = self.pr("one", {"app/one.py": "A = 1\n"})
        sb.poll()
        sb.approve(first)
        self.assertIn(first, sb.poll()["merged"])
        script = 'printf "claim=Beam holds\\naction=Load beam\\nobserved=No bend\\n" > "$KIT_EVIDENCE_DIR/journey.txt"\n'
        number = self.pr("claim", {"tests/proofs/greet.sh": script})
        result = sb.poll()
        self.assertTrue(result["auto_merge"], result)
        self.assertNotIn(number, result["merged"])
        self.assertIn("observations.txt", json.dumps(result["waiting"]))
        sb.approve(number)
        self.assertIn(number, sb.poll()["merged"])

    def test_owner_only_changes_never_auto_merge(self):
        sb = self.sb
        sb.kit_run(["audit", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]")
        first = self.pr("one", {"app/one.py": "A = 1\n"})
        sb.poll()
        sb.approve(first)
        sb.poll()
        number = self.pr("wf", {".github/workflows/extra.yml": "name: extra\n"})
        result = sb.poll()
        self.assertTrue(result["auto_merge"])
        self.assertNotIn(number, result["merged"])
        self.assertIn("owner-only files", json.dumps(result.get("waiting")))
        status = json.loads(git(["show", "refs/kit/status:status.json"], sb.base))
        self.assertEqual(status["stats"]["merges"], 5, "4 seeded + 1 real")
        self.assertTrue(status["auto_merge"]["on"])
        section = dashboard.repo_section(status, now=status["updated"] + 30)
        self.assertIn("<div class=ok>Runner %s last polled 30s ago</div>" % status["last_poll"]["host"],
                      dashboard.runner_line([status], status["updated"] + 30))
        self.assertIn("<span class=ok>polled 30s ago</span>", section)
        self.assertIn("last poll: checked 1 PR: 1 passed &middot; merged 0 PRs", section)
        view = os.path.join(sb.dir, "view.html")
        git(["fetch", "-q", "upstream"], sb.agent)
        sb.kit_run(["dashboard", "--repo-view", view], sb.agent, "agent")
        with open(view) as handle:
            page = handle.read()
        self.assertIn("Compliant", page)
        self.assertIn("<td>#%d " % number, page)
        self.assertIn("owner-only file changed: .github/workflows/extra.yml", page)
        self.assertIn("Auto-merge: ON", page)


class ConditionTest(unittest.TestCase):
    def setUp(self):
        self.settings = load_text("option auto-merge on\noption auto-merge-min-prs 5\n" + TRUSTED)
        now = time.time()
        self.now = now
        self.audit = {"ok": True, "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 3600)), "repos": {}}
        self.state = {"merges": [{"pr": 1, "at": now - 100, "opened": now - 200}, {"pr": 2, "at": now - 50, "opened": now - 90}]
                      + [{"pr": 3 + i, "at": now - 40 + i, "opened": now - 90} for i in range(3)]}

    def status(self, **change):
        args = dict(settings=self.settings, state=self.state, audit=self.audit, slips=[], todos=0)
        args.update(change)
        return automation.auto_merge_status(now=self.now, **args)

    def test_each_condition_alone_keeps_it_off(self):
        self.assertTrue(self.status()["on"])
        old = dict(self.audit, time="2026-01-01T00:00:00Z")
        for change in ({"audit": None}, {"audit": dict(self.audit, ok=False)}, {"audit": old},
                       {"state": dict(self.state, events=[{"kind": "revert", "commit": "x", "at": self.now - 60}])},
                       {"state": dict(self.state, events=[{"kind": "owner-override", "commit": "y", "at": self.now - 60}])},
                       {"slips": ["0123456789ab"]}, {"todos": 1}):
            self.assertFalse(self.status(**change)["on"], change)
        self.assertFalse(automation.auto_merge_status(load_text("option auto-merge off\n" + TRUSTED), self.state,
                                                      self.audit, [], 0, now=self.now)["on"], "the Owner can turn it off")
        future = dict(self.audit, time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now + 86400)))
        self.assertFalse(self.status(audit=future)["on"], "a future-dated audit is not fresh")

    def test_auto_merge_is_opt_in(self):
        status = self.status(settings=load_text("option auto-merge-min-prs 5\n" + TRUSTED))
        self.assertTrue(all(c["ok"] for c in status["conditions"]))
        self.assertFalse(status["on"], "off until the Owner sets `option auto-merge on`")
        self.assertIn("option auto-merge on", automation.render_auto_merge(status)[0])

    def test_no_trusted_reviewer_keeps_it_off(self):
        for rows in ("", 'reviewer  test  run="sh x.sh"  trusted=no\n'):
            status = self.status(settings=load_text("option auto-merge on\noption auto-merge-min-prs 5\n" + rows))
            self.assertFalse(status["on"], rows)
            self.assertIn("a trusted peer reviewer is set up", [c["name"] for c in status["conditions"] if not c["ok"]])

    def test_min_prs_parses_safely_with_a_floor_of_five(self):
        for value, want in (("1", 5), ("0", 5), ("-3", 5), ("twenty", 20), ("", 20), ("7", 7)):
            self.assertEqual(automation.min_prs(load_text("option auto-merge-min-prs %s\n" % value if value else "")), want, value)
        self.assertFalse(self.status(settings=load_text("option auto-merge on\noption auto-merge-min-prs 1\n" + TRUSTED),
                                     state={"merges": self.state["merges"][:1]})["on"], "one merge never reaches the floor")

    def test_stats(self):
        state = dict(merges=self.state["merges"][:2], verdicts={"a": {"ok": True, "seconds": 10}, "b": {"ok": False, "seconds": 20}})
        found = automation.stats(state)
        self.assertEqual((found["merges"], found["full_checks_passed"], found["mean_full_check_s"], found["mean_pr_to_main_s"]),
                         (2, 1, 15.0, 70.0))

    def test_door_slips_need_an_earlier_owner_yes(self):
        comments = [{"author": "owner", "body": "kit door yes aaaaaaaaaaaa", "created_at": 1},
                    {"author": "agent", "body": "kit door used aaaaaaaaaaaa", "created_at": 2},
                    {"author": "agent", "body": "kit door used bbbbbbbbbbbb", "created_at": 3},
                    {"author": "owner", "body": "kit door yes bbbbbbbbbbbb", "created_at": 4}]
        self.assertEqual(automation.door_slips(comments, "owner", ["owner", "agent"]), ["bbbbbbbbbbbb"])

    def test_door_used_lines_from_outsiders_do_not_count(self):
        comments = [{"author": "mallory", "body": "kit door used cccccccccccc", "created_at": 1},
                    {"author": "mallory", "body": "kit door yes dddddddddddd", "created_at": 2},
                    {"author": "agent", "body": "kit door used dddddddddddd", "created_at": 3}]
        self.assertEqual(automation.door_slips(comments, "owner", ["owner", "agent", "kit-gatekeeper[bot]"]), ["dddddddddddd"])


def bare_workspace(root):
    """A Workspace with only its state folder: enough for state.json, no clone."""
    ws = runner.Workspace.__new__(runner.Workspace)
    ws.root = root
    return ws


class StateRaceTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.ws = bare_workspace(self.dir)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_a_slow_poll_does_not_wipe_a_revert_or_a_bot_stamp_recorded_meanwhile(self):
        ws = self.ws
        inside = threading.Event()

        def slow_verdict(state):  # the poll's write, landing while a sweep and a maintenance run want to write too
            inside.set()
            time.sleep(0.5)
            state.setdefault("verdicts", {})["1:base:head"] = {"ok": True}

        poll = threading.Thread(target=ws.update_state, args=(slow_verdict,))
        poll.start()
        inside.wait(5)
        others = [threading.Thread(target=ws.update_state, args=(lambda s: automation.record_event(s, "revert", "abc"),)),
                  threading.Thread(target=ws.update_state, args=(lambda s: s.setdefault("bots", {}).__setitem__("refresh", 123.0),))]
        for t in others:
            t.start()
        for t in [poll] + others:
            t.join(10)
        state = ws.load_state()
        self.assertEqual(state["verdicts"], {"1:base:head": {"ok": True}})
        self.assertEqual([e["kind"] for e in state["events"]], ["revert"])
        self.assertEqual(state["bots"], {"refresh": 123.0})

    def test_concurrent_writers_lose_no_update(self):
        def bump(state):
            state["n"] = state.get("n", 0) + 1

        threads = [threading.Thread(target=lambda: [self.ws.update_state(bump) for _ in range(25)]) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(self.ws.load_state()["n"], 200)
        self.assertEqual([n for n in os.listdir(self.dir) if n.endswith(".tmp")], [])


class BotIsolationTest(unittest.TestCase):
    def test_one_failing_bot_is_reported_stamped_and_the_rest_still_run(self):
        from kit import scheduled
        folder = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        ws = bare_workspace(folder)
        settings = load_text('maintenance  a  run="x"  every=daily\nmaintenance  b  run="y"  every=daily\n')
        calls = []

        def run_bot(_ws, row, _user):
            calls.append(row.name)
            if row.name == "a":
                raise errors.KitError("the bot's change holds a secret; nothing pushed")
            return {"bot": row.name, "pr": None, "line": "%s: nothing to change" % row.name}

        with mock.patch.object(scheduled, "run_bot", side_effect=run_bot), mock.patch.object(scheduled, "report", return_value=41):
            out = scheduled.maintenance(ws, settings, None)
        self.assertEqual(calls, ["a", "b"])
        self.assertEqual([o["line"] for o in out], ["a: FAILED (issue #41)", "b: nothing to change"])
        self.assertEqual(sorted(ws.load_state()["bots"]), ["a", "b"], "a failed bot is stamped too, so it is not retried every run")


class RepoIsolationTest(unittest.TestCase):
    def test_one_failing_repo_does_not_stop_the_others(self):
        from kit import autocmd, commands, friendly
        done = []

        def workspace(repo, _gh, _host):
            if repo == "org/broken":
                raise errors.KitError("org/broken has no main branch")
            ws = mock.Mock(repo=repo)
            return ws

        with mock.patch.object(autocmd.hostmod, "load"), mock.patch.object(autocmd.github, "for_role"), \
                mock.patch.object(commands, "host_repos", return_value=["org/broken", "org/app"]), \
                mock.patch.object(autocmd.runner, "Workspace", side_effect=workspace), \
                mock.patch.object(autocmd.runner, "run_pinned", return_value=None), \
                mock.patch.object(friendly, "report", return_value=1) as reported, mock.patch("sys.stdout"):
            code = autocmd.each_repo(mock.Mock(), lambda ws, settings, user: done.append(ws.repo), "runner nightly")
        self.assertEqual((code, done), (1, ["org/app"]))
        self.assertIn("org/broken", reported.call_args[0][1])


class MergeGateTest(unittest.TestCase):
    """runner.merge() never auto-merges a PR that neither the Owner nor a trusted reviewer approved."""

    def ws(self, reviews):
        pr = {"number": 7, "head_sha": "h" * 40, "author": "agent", "state": "open", "base": "main"}
        ws = mock.Mock()
        ws.target = "main"
        ws.tip.return_value = "b" * 40
        ws.gh.get_pr.return_value = pr
        ws.gh.reviews.return_value = []
        ws.load_state.return_value = {"verdicts": {}, "reviews": {runner.review_key(pr, "b" * 40): reviews}}
        return ws

    def merge(self, reviews):
        settings = load_text("role owner github=owner\nrole agent github=agent\n")
        record = {"ok": True, "sign_off": [], "tree": "t" * 40, "base": "b" * 40, "pr_head": "h" * 40}
        return runner.merge(self.ws(reviews), 7, settings, record, {"on": True})

    def test_auto_merge_without_a_counting_review_is_refused(self):
        with self.assertRaises(errors.KitError) as caught:
            self.merge([])
        self.assertIn("neither the Owner's approval nor an approving review", str(caught.exception))
        advisory = [{"tool": "x", "head": "h" * 40, "base": "b" * 40, "verdict": "approve", "counts": False}]
        with self.assertRaises(errors.KitError):
            self.merge(advisory)

    def test_a_counting_review_passes_that_gate(self):
        good = [{"tool": "x", "head": "h" * 40, "base": "b" * 40, "verdict": "approve", "counts": True}]
        with self.assertRaises(Exception) as caught:  # the mock workspace stops it at a later step
            self.merge(good)
        self.assertNotIn("neither the Owner's approval", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
