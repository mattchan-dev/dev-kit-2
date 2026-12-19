"""Two Runner hosts, one active: switching mid-queue loses no job, two hosts are never active, and a certificate
signed by the other host's key still verifies."""
import json
import os
import sys
import unittest

from harness import Sandbox, git

from kit import hosts


class HostSwitchTest(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox(extra_settings='check switch run="sh tests/switch.sh" queue=standard\n')
        self.sb.add_host("mac-b")
        self.sb.add_second_key_to_lock()
        git(["pull", "-q", "origin", "main"], self.sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
        self.sb.write(self.sb.owner, "tests/switch.sh", "#!/bin/sh\nexit 0\n")
        git(["add", "-A"], self.sb.owner)
        git(["commit", "-qm", "owner-override: test hook"], self.sb.owner)
        git(["push", "-q", "origin", "HEAD:main"], self.sb.owner, env={"KIT_FAKE_PUSHER": "owner"})

    def tearDown(self):
        self.sb.cleanup()

    def switch_script(self) -> str:
        env = self.sb.env("kit-gatekeeper[bot]", "mac-b")
        exports = " ".join("%s='%s'" % (k, env[k]) for k in ("KIT_GITHUB_FAKE", "KIT_GITHUB_ACTOR", "KIT_FAKE_PUSHER", "KIT_HOST_CONFIG"))
        return "#!/bin/sh\nenv %s %s %s host switch mac-b --repo org/app\n" % (exports, sys.executable, self.sb.kit)

    def test_switching_mid_queue_loses_no_job_and_the_standby_key_verifies(self):
        sb = self.sb
        self.assertTrue(sb.poll("wsl-a")["actions"], "the first poll registers wsl-a as active and reports the owner-override commits")
        self.assertTrue(sb.poll("mac-b").get("standby"), "the second host registers on standby")
        sb.branch("first")
        sb.commit({"app/main.py": "print('first')\n", "tests/switch.sh": self.switch_script()}, "first PR asks for a switch while it runs")
        first = sb.open_pr("first")
        sb.branch("second")
        sb.commit({"app/main.py": "print('second')\n"}, "second")
        second = sb.open_pr("second")
        a = sb.poll("wsl-a")
        self.assertEqual(a["checked"], [{"pr": first, "ok": True}], a)
        self.assertEqual(a["left_for_next_host"], [second])
        self.assertIn("handed over to mac-b", a["actions"])
        self.assertTrue(sb.poll("wsl-a").get("standby"), "the old host takes nothing after the handover")
        sb.approve(second)
        b = sb.poll("mac-b")
        self.assertIn({"pr": second, "ok": True}, b["checked"], b)
        self.assertIn(second, b["merged"], "a certificate from the mac-b key verifies against kit.lock")
        tree = git(["rev-parse", "main^{tree}"], sb.base)
        self.assertIn('"host": "mac-b"', git(["show", "refs/kit/pass-certificates/%s:certificate.json" % tree], sb.base))
        self.assertIn(first, [c["pr"] for c in b["checked"]], "the job finished on the old host is re-checked, not lost")

    def test_a_standby_host_fetches_the_active_hosts_status_and_takes_no_pr(self):
        sb = self.sb
        sb.poll("wsl-a")
        sb.poll("mac-b")
        sb.branch("waiting")
        sb.commit({"app/main.py": "print('waiting')\n"}, "a PR for the active host")
        pr = sb.open_pr("waiting")
        self.assertEqual(sb.poll("wsl-a")["checked"], [{"pr": pr, "ok": True}])
        standby = sb.poll("mac-b")
        self.assertTrue(standby.get("standby"))
        self.assertEqual(standby["checked"], [], "the standby host only reads")
        work_b = os.path.join(sb.dir, "hosts", "mac-b", "state", "org_app", "repo")
        status = json.loads(git(["show", "refs/kit/status:status.json"], work_b))
        self.assertEqual(status["last_poll"]["host"], "wsl-a")
        self.assertIn(pr, [p["pr"] for p in status["last_poll"]["prs"]], "the standby dashboard sees the active host's PR list")

    def test_two_hosts_are_never_active(self):
        sb = self.sb
        sb.poll("wsl-a")
        sb.poll("mac-b")
        work_a = os.path.join(sb.dir, "hosts", "wsl-a", "state", "org_app", "repo")
        work_b = os.path.join(sb.dir, "hosts", "mac-b", "state", "org_app", "repo")
        env = {"KIT_FAKE_PUSHER": "kit-gatekeeper[bot]"}
        data_a, commit_a = hosts.load(work_a, env)
        data_b, commit_b = hosts.load(work_b, env)
        self.assertEqual(commit_a, commit_b)
        self.assertTrue(hosts.save(work_a, dict(data_a, active="wsl-a", state="active"), commit_a, env))
        self.assertFalse(hosts.save(work_b, dict(data_b, active="mac-b", state="active"), commit_b, env),
                         "a write based on a stale read is refused")
        seen = []
        hosts.request_switch(work_b, "mac-b", env=env)
        seen.append(hosts.load(work_a, env)[0])
        hosts.finish_drain(work_a, "wsl-a", env)
        seen.append(hosts.load(work_b, env)[0])
        for data in seen:
            active = [h for h in ("wsl-a", "mac-b") if hosts.may_take_jobs(data, h)]
            self.assertLessEqual(len(active), 1, data)
        self.assertEqual(seen[0]["state"], "draining")
        self.assertEqual(seen[-1]["active"], "mac-b")


if __name__ == "__main__":
    unittest.main()
