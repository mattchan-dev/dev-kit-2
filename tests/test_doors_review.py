"""Release 3 "done when": `kit door` for an ask-first and a one-way door both stop without the Owner's yes, and a
batch yes clears only the ask-first one; a review by the authoring session is rejected; a test run as the runner user
cannot read the reviewer user's logins. Plus: one-way yes is single-use, only the Owner's comments count, the doors
list comes from the target branch, trusted-tool gating, accepted skips and the second model for owner-only files."""
import json
import re
import os
import subprocess
import tempfile
import unittest

from harness import SandboxTest, can_sudo_nobody, git

DOORS = ("door  testflight-upload  ask-first\n"
         "door  app-store-release  one-way  msg=\"customers get this build\"\n")
ISSUE = "kit: door requests"


def owner_says(sb, text):
    gh = sb.fake("owner")
    gh.add_comment("org/app", gh.find_issue("org/app", ISSUE), text)


def door_ids(sb):
    gh = sb.fake("x")
    number = gh.find_issue("org/app", ISSUE)
    found = re.findall(r"Door request `(\w+)`: (\S+) \(", "\n".join(c["body"] for c in gh.list_comments("org/app", number))) if number else []
    return {name: rid for rid, name in found}


class DoorTest(SandboxTest):
    extra_settings = DOORS

    def door(self, name, marker, *extra):
        out = os.path.join(self.sb.dir, marker)
        proc = self.sb.kit_run(["door", name] + list(extra) + ["--", "touch", out], self.sb.agent, "agent", check=False)
        return proc, os.path.exists(out)

    def marks(self):
        from kit import preflight
        args = []
        for habit, _ in preflight.HABITS:
            args += ["--mark", "%s: applied" % habit]
        return args

    def test_both_doors_stop_without_a_yes_and_a_batch_yes_clears_only_ask_first(self):
        sb = self.sb
        sb.branch("work")
        proc, ran = self.door("testflight-upload", "uploaded")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertFalse(ran)
        self.assertIn("needs the Owner's yes", proc.stdout)
        proc, ran = self.door("app-store-release", "released", *self.marks())
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertFalse(ran)
        ids = door_ids(sb)
        self.assertEqual(set(ids), {"testflight-upload", "app-store-release"})
        sb.fake("agent").add_comment("org/app", sb.fake("x").find_issue("org/app", ISSUE), "kit door yes ask-first\nkit door yes " + ids["app-store-release"])
        self.assertFalse(self.door("testflight-upload", "uploaded")[1], "the agent's own yes does not count")
        owner_says(sb, "kit door yes ask-first")
        proc, ran = self.door("testflight-upload", "uploaded")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(ran)
        proc, ran = self.door("app-store-release", "released", *self.marks())
        self.assertEqual(proc.returncode, 3)
        self.assertFalse(ran, "a batch yes never opens a one-way door")

    def test_one_way_yes_covers_one_run_and_needs_the_checklist(self):
        sb = self.sb
        sb.branch("work")
        proc, _ = self.door("app-store-release", "released")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("preflight habit", proc.stderr)
        self.assertEqual(door_ids(sb), {}, "no request without the checklist")
        self.door("app-store-release", "released", *self.marks())
        rid = door_ids(sb)["app-store-release"]
        body = [c["body"] for c in sb.fake("x").list_comments("org/app", sb.fake("x").find_issue("org/app", ISSUE)) if rid in c["body"]][0]
        self.assertIn("customers get this build", body)
        self.assertIn("- [x] Plan first: applied", body)
        owner_says(sb, "kit door yes " + rid)
        proc, ran = self.door("app-store-release", "released", *self.marks())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(ran)
        os.unlink(os.path.join(sb.dir, "released"))
        proc, ran = self.door("app-store-release", "released", *self.marks())
        self.assertEqual(proc.returncode, 3)
        self.assertFalse(ran, "a one-way yes is spent after one run")
        self.assertIn("already used", proc.stdout)

    def test_the_doors_list_comes_from_the_target_branch(self):
        sb = self.sb
        sb.branch("sneaky")
        with open(os.path.join(sb.agent, "kit-settings")) as handle:
            text = handle.read()
        sb.commit({"kit-settings": text.replace("app-store-release  one-way", "app-store-release  ask-first")}, "Relax a door")
        owner_says_later = self.door("app-store-release", "released")[0]
        self.assertNotEqual(owner_says_later.returncode, 0)
        self.assertIn("preflight habit", owner_says_later.stderr, "still one-way: the branch's kit-settings is ignored")
        proc, _ = self.door("no-such-door", "x")
        self.assertIn("no door named", proc.stderr)


FAKE_REVIEWER = """#!/bin/sh
prompt=$(cat)
case "$prompt" in *"connection test"*) ;; *) [ -f diff.patch ] && [ -f evidence.md ] && [ -f rules.md ] || { echo "no packet"; exit 1; } ;; esac
v="${FAKE_VERDICT:-approve}"
printf '{"session_id": "%s", "result": "## Implementation review\\\\nfine\\\\n## Design review\\\\nno design impact\\\\n%sVERDICT: %s"}\\n' "${FAKE_SESSION:-fresh-1}" "${FAKE_ACCEPT:-}" "$v"
"""


class ReviewTest(SandboxTest):
    def setUp(self):
        tool = tempfile.mktemp(prefix="kit-fake-reviewer-", suffix=".sh")
        with open(tool, "w") as handle:
            handle.write(FAKE_REVIEWER)
        self.tool = tool
        self.extra_settings = ('reviewer  test   run="sh %s"  session=json:session_id  version="echo 3.1.0"  min-version=2.0  trusted=yes\n'
                               'reviewer  other  run="sh %s"  session=json:session_id  trusted=yes\n' % (tool, tool))
        super().setUp()

    def tearDown(self):
        os.unlink(self.tool)
        super().tearDown()

    def trust_tools(self, *names):
        for name in names or ("test", "other"):
            out = self.sb.kit_run(["peer-review", "--test", name, "--repo", "org/app"], self.sb.dir, "kit-gatekeeper[bot]").stdout
            self.assertIn("PASS " + name, out)

    def pr(self, files, title, **marks):
        sb = self.sb
        sb.branch(title.lower().replace(" ", "-"))
        sb.commit(files, title)
        return sb.open_pr(title, **marks)

    def review_comment(self, number):
        found = self.sb.fake("x").find_comment("org/app", number, "<!-- kit:review -->")
        return found["body"] if found else ""

    def test_a_review_by_the_authoring_session_is_rejected(self):
        sb = self.sb
        self.trust_tools("test")
        number = self.pr({"app/util.py": "X = 1\n"}, "Add a helper")
        result = sb.poll(FAKE_SESSION="session-1")
        self.assertEqual(result["checked"], [{"pr": number, "ok": True}], result)
        sb.approve(number)
        result = sb.poll(FAKE_SESSION="session-1")
        self.assertNotIn(number, result["merged"])
        self.assertIn("rejected: this is the author's own session", self.review_comment(number))
        self.assertIn("no approving review", json.dumps(result.get("waiting")))

    def test_a_fresh_trusted_review_lets_the_owner_merge_and_can_accept_a_skip(self):
        sb = self.sb
        self.trust_tools()
        from kit import preflight
        marks = ["%s: applied" % h for h, _ in preflight.HABITS if not h.startswith(("Peer review", "Plan first"))]
        marks.append("Plan first: skipped: one-line helper")
        number = self.pr({"app/util.py": "X = 1\n"}, "Add a helper", marks=marks)
        sb.poll(FAKE_SESSION="fresh-7", FAKE_ACCEPT="ACCEPT-SKIP: Plan first\\n")
        box = sb.fake("x").find_comment("org/app", number, preflight.SIGN_OFF_MARKER)["body"]
        self.assertNotIn("Plan first", box, "a trusted reviewer accepted the skip")
        self.assertIn("counts: trusted tool, fresh session", self.review_comment(number))
        sb.approve(number)
        self.assertIn(number, sb.poll()["merged"])

    def test_an_untested_tool_is_advice_only(self):
        sb = self.sb
        number = self.pr({"app/util.py": "X = 1\n"}, "Add a helper")
        sb.poll()
        sb.approve(number)
        result = sb.poll()
        self.assertNotIn(number, result["merged"])
        self.assertIn("has not passed on this host", self.review_comment(number))

    def test_owner_only_files_need_a_second_model(self):
        sb = self.sb
        self.trust_tools("test")
        number = self.pr({".github/workflows/extra.yml": "name: extra\n"}, "Add a workflow")
        sb.poll()
        sb.approve(number)
        result = sb.poll()
        self.assertIn("second model", json.dumps(result.get("waiting")), result)
        self.trust_tools("other")
        sb.kit_run(["peer-review", "--pr", str(number), "--again", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]")
        self.assertIn(number, sb.poll()["merged"])


class ParseTest(unittest.TestCase):
    def test_session_and_review_from_the_starting_tools_output_shapes(self):
        from kit import review
        claude = '{"type":"result","session_id":"abc","result":"## Implementation review\\nok\\n## Design review\\nfine\\nVERDICT: approve"}'
        self.assertEqual(review.session_from(claude, "json:session_id"), "abc")
        self.assertEqual(review.parse(claude)["verdict"], "approve")
        codex = ('{"type":"thread.started","thread_id":"t-1"}\n'
                 '{"type":"item.completed","item":{"type":"agent_message","text":"## Implementation review\\nx\\n## Design review\\ny\\nVERDICT: changes"}}\n'
                 '{"type":"turn.completed","usage":{}}')
        self.assertEqual(review.session_from(codex, "json:thread_id"), "t-1")
        self.assertEqual(review.parse(codex)["verdict"], "changes")
        self.assertEqual(review.parse("VERDICT: approve")["verdict"], "", "a review without both parts does not count")


class SeparationTest(unittest.TestCase):
    def test_the_runner_user_cannot_read_the_reviewer_users_logins(self):
        from kit import hostsetup
        self.assertTrue(can_sudo_nobody(), "this test needs `sudo -n -u nobody` to act as another OS user")
        home = tempfile.mkdtemp(prefix="kit-reviewer-home-")
        try:
            logins = os.path.join(home, ".claude.json")
            with open(logins, "w") as handle:
                handle.write("{}")
            os.chmod(logins, 0o644)
            os.chmod(home, 0o755)
            self.assertTrue(hostsetup.check_separation("nobody", [logins]), "an open home is caught")
            os.chmod(home, 0o700)
            self.assertEqual(hostsetup.check_separation("nobody", [logins]), [])
            self.assertEqual(hostsetup.check_separation("nobody", [home]), [])
        finally:
            subprocess.run(["rm", "-rf", home])

    def test_host_setup_closes_the_reviewer_home(self):
        from kit import hostsetup
        steps = hostsetup.plan("linux", "kit.pyz", {"runner": "kit-runner", "gatekeeper": "kit-gatekeeper", "reviewer": "kit-reviewer"}, [])
        commands = [c for s in steps for c in s.commands]
        self.assertIn(["chmod", "700", "/home/kit-reviewer"], commands)


if __name__ == "__main__":
    unittest.main()
