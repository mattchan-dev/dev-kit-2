"""Release 4 "done when": a nightly run, a release run and a maintenance bot each produce a PR or a report and merge
nothing; auto-merge stays off for a project that fails any one of its four conditions and turns on when all four are
met. Plus stats in refs/kit/status."""
import json
import os
import tempfile
import time
import unittest

from harness import SandboxTest, git
from test_doors_review import FAKE_REVIEWER

from kit import automation
from kit.settings import load_text

FEATURES = ('feature "greets the user"  proof="python3 app/main.py | grep -q hello"  required=yes\n'
            'feature "shows the about page"  proof="test -f app/about.txt"\n'
            'maintenance  refresh  run="mkdir -p data && echo refreshed > data/refresh.txt"  every=daily  title="refresh data"\n')
GLOSSARY = "# Glossary\n\n- **greets the user**: says hello.\n- **shows the about page**: about text.\n"


def read_state(sb):
    with open(sb.state) as handle:
        return json.load(handle)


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
        nightly = self.gk("runner", "nightly")
        self.assertTrue(nightly["pr"] or nightly["report"], nightly)
        if nightly["pr"]:
            pr = gh.get_pr("org/app", nightly["pr"])
            self.assertEqual(pr["title"], "Nightly: flaky list in STATUS")
        release = self.gk("runner", "release-run")
        self.assertEqual(release["broken"], ["shows the about page"])
        issue = [i for i in read_state(sb)["issues"] if i["number"] == release["report"]][0]
        self.assertIn("shows the about page: **FAILS**", issue["body"])
        self.assertIn("kit test-drive --feature 'shows the about page'", issue["body"])
        bot = self.gk("runner", "maintenance", "--now")
        self.assertTrue(bot["pr"], bot)
        bot_pr = gh.get_pr("org/app", bot["pr"])
        self.assertEqual(bot_pr["title"], "refresh: refresh data")
        self.assertEqual(git(["show", "kit/bot-refresh:data/refresh.txt"], sb.base), "refreshed")
        out = sb.kit_run(["runner", "maintenance", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]").stdout
        self.assertIn("no maintenance bot due", out)
        self.assertEqual(sb.main_tip(), tip, "scheduled runs merge nothing")

    def test_a_failing_nightly_is_reported(self):
        sb = self.sb
        git(["pull", "-q", "origin", "main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
        sb.write(sb.owner, "app/main.py", "print('bye')\n")
        git(["commit", "-qam", "owner-override: try something"], sb.owner)
        git(["push", "-q", "origin", "HEAD:main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
        nightly = self.gk("runner", "nightly")
        self.assertFalse(nightly["ok"])
        issue = [i for i in read_state(sb)["issues"] if i["number"] == nightly["report"]][0]
        self.assertIn("proofs", issue["body"])


class HungMaintenanceBotTest(SandboxTest):
    extra_settings = 'maintenance  stuck  run="sleep 60 & sleep 60"  every=daily  timeout=2\n'

    def test_a_bot_past_its_timeout_is_stopped_and_reported(self):
        sb = self.sb
        tip = sb.main_tip()
        started = time.time()
        out = sb.kit_run(["runner", "maintenance", "--repo", "org/app", "--now"], sb.dir, "kit-gatekeeper[bot]").stdout
        self.assertLess(time.time() - started, 30, "the bot's process group was stopped at timeout=")
        bot = json.loads([l for l in out.splitlines() if l.startswith("{")][-1])
        self.assertIn("FAILED", bot["line"])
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
        self.extra_settings = ('option   auto-merge-min-prs  1\n'
                               'reviewer  test  run="sh %s"  session=json:session_id  trusted=yes\n' % self.tool)
        super().setUp()
        self.sb.kit_run(["peer-review", "--test", "test", "--repo", "org/app"], self.sb.dir, "kit-gatekeeper[bot]")

    def tearDown(self):
        os.unlink(self.tool)
        super().tearDown()

    def pr(self, name, files):
        self.sb.branch(name)
        self.sb.commit(files, "Change " + name)
        return self.sb.open_pr("Change " + name)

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
        gh = sb.fake("agent")
        issue = gh.find_issue("org/app", "kit: door requests") or gh.open_issue("org/app", "kit: door requests", "")
        gh.add_comment("org/app", issue, "kit door used 0123456789ab")
        third = self.pr("three", {"app/three.py": "C = 3\n"})
        result = sb.poll()
        self.assertFalse(result["auto_merge"], "a one-way door was used without the Owner's yes")
        self.assertNotIn(third, result["merged"])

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
        self.assertEqual(status["stats"]["merges"], 1)
        self.assertTrue(status["auto_merge"]["on"])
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
        self.settings = load_text("option auto-merge-min-prs 2\n")
        now = time.time()
        self.now = now
        self.audit = {"ok": True, "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 3600)), "repos": {}}
        self.state = {"merges": [{"pr": 1, "at": now - 100, "opened": now - 200}, {"pr": 2, "at": now - 50, "opened": now - 90}]}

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
        self.assertFalse(automation.auto_merge_status(load_text("option auto-merge off\noption auto-merge-min-prs 2\n"), self.state,
                                                      self.audit, [], 0, now=self.now)["on"], "the Owner can turn it off")

    def test_stats(self):
        state = dict(self.state, verdicts={"a": {"ok": True, "seconds": 10}, "b": {"ok": False, "seconds": 20}})
        found = automation.stats(state)
        self.assertEqual((found["merges"], found["full_checks_passed"], found["mean_full_check_s"], found["mean_pr_to_main_s"]),
                         (2, 1, 15.0, 70.0))

    def test_door_slips_need_an_earlier_owner_yes(self):
        comments = [{"author": "owner", "body": "kit door yes aaaaaaaaaaaa", "created_at": 1},
                    {"author": "agent", "body": "kit door used aaaaaaaaaaaa", "created_at": 2},
                    {"author": "agent", "body": "kit door used bbbbbbbbbbbb", "created_at": 3},
                    {"author": "owner", "body": "kit door yes bbbbbbbbbbbb", "created_at": 4}]
        self.assertEqual(automation.door_slips(comments, "owner"), ["bbbbbbbbbbbb"])


if __name__ == "__main__":
    unittest.main()
