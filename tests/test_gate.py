"""Release 1 "done when" tests that run on one machine: the gate end to end on a sandbox repo with a fake GitHub."""
import json
import os
import shutil
import subprocess
import sys
import unittest

from harness import DEFAULT_MARKS, Sandbox, SandboxTest, git, pyz, require_sudo_nobody

from kit import preflight


class GateTest(SandboxTest):
    def test_kit_pr_keeps_the_description_on_github_and_the_changelog_short(self):
        sb = self.sb
        sb.branch("receipts")
        sb.commit({"app/about.txt": "Receipts\n"}, "About")
        summary = "Download receipts"
        description = "Customers can now get receipts without calling support."
        details = "Reuses the payment API."
        args = ["pr", "--summary", summary, "--description", description, "--technical-details", details]
        opened = sb.kit_run(args, sb.agent, "agent").stdout
        number = int(opened.split("PR #")[1].split()[0])
        self.assertNotIn("Tip:", opened)
        sb.kit_run(["pr", "--summary", "Find your receipts"], sb.agent, "agent")
        body = sb.fake("x").get_pr("org/app", number)["body"]
        self.assertIn("Find your receipts\n\n## ELI10\n\n" + description + "\n\n## Technical details\n\n" + details, body)
        self.assertEqual(body.count(description), 1)
        path = git(["diff", "--name-only", "upstream/main..HEAD", "--", "changelog.d"], sb.agent)
        self.assertEqual(git(["show", "HEAD:" + path], sb.agent), summary)

    def test_planted_violation_turns_the_pr_red(self):
        sb = self.sb
        sb.branch("debug-log")
        sb.commit({"app/main.py": "print('hello')\nconsole.log('debug')\n"}, "Add a debug log")
        number = sb.open_pr("Add a debug log")
        summary = sb.poll()
        self.assertEqual(summary["checked"], [{"pr": number, "ok": False}])
        comment = sb.fake("x").find_comment("org/app", number, "<!-- kit:status -->")
        self.assertIn("FAIL **rules**", comment["body"])
        self.assertIn("use the logger", comment["body"])
        self.assertEqual(git(["for-each-ref", "refs/kit/pass-certificates/"], sb.base), "")

    def test_kit_pr_titles_a_new_pr_from_the_summary_and_a_rerun_keeps_that_title(self):
        sb = self.sb
        sb.branch("greeting-title")
        sb.commit({"app/main.py": "print('hi')\n"}, "Shorter greeting")
        number = sb.open_pr("The greeting says hi")
        self.assertEqual(sb.fake("x").get_pr("org/app", number)["title"], "The greeting says hi")
        self.assertEqual(sb.open_pr("A different summary", confirm_overview=False), number)
        self.assertEqual(sb.fake("x").get_pr("org/app", number)["title"], "The greeting says hi")

    def test_kit_pr_commits_name_the_agent_whatever_identity_the_clone_and_env_give(self):
        sb = self.sb
        sb.branch("greeting-identity")
        git(["config", "user.name", "Someone Else"], sb.agent)
        git(["config", "user.email", "someone@example.invalid"], sb.agent)
        sb.commit({"app/main.py": "print('hi')\n"}, "Shorter greeting")
        overview_file = os.path.join(sb.agent, "docs", "overview", "app.md")
        with open(overview_file, "a") as handle:
            handle.write("\nThe greeting is short.\n")
        git(["commit", "-qam", "Describe the greeting"], sb.agent)
        other = {"GIT_AUTHOR_NAME": "Env Person", "GIT_AUTHOR_EMAIL": "env@example.invalid",
                 "GIT_COMMITTER_NAME": "Env Person", "GIT_COMMITTER_EMAIL": "env@example.invalid"}
        sb.kit_run(["pr", "--summary", "The greeting says hi", "--session", "test:session-1"], sb.agent, "agent", **other)
        made = git(["log", "--format=%an <%ae>|%cn <%ce>|%s", "upstream/main..HEAD"], sb.agent).splitlines()
        agent = "agent <agent@users.noreply.github.com>"
        own = sorted(line.rsplit("|", 1)[1] for line in made if line.startswith(agent + "|" + agent + "|"))
        self.assertEqual(own, ["Add changelog entry", "Confirm overview for app"], made)
        self.assertNotIn("Env Person", "\n".join(made))

    def test_kit_pr_without_a_summary_titles_a_new_pr_from_the_first_commit(self):
        sb = self.sb
        sb.branch("greeting-no-summary")
        sb.commit({"app/main.py": "print('hi')\n"}, "Shorter greeting")
        sb.commit({"app/main.py": "print('hi!')\n"}, "Louder greeting")
        out = sb.kit_run(["pr", "--session", "test:session-1"], sb.agent, "agent").stdout
        self.assertIn("--description", out)
        number = int(out.split("PR #")[1].split()[0])
        self.assertEqual(sb.fake("x").get_pr("org/app", number)["title"], "Shorter greeting")

    def test_kit_pr_with_no_commits_ahead_of_main_is_a_plain_error_and_leaves_nothing(self):
        sb = self.sb
        sb.branch("nothing-yet")
        before = git(["rev-parse", "HEAD"], sb.agent).strip()
        for extra in ([], ["--summary", "Nothing yet"], ["--title", "Nothing yet"]):
            proc = sb.kit_run(["pr", "--session", "test:session-1"] + extra, sb.agent, "agent", check=False)
            self.assertNotEqual(proc.returncode, 0, extra)
            self.assertIn("no commits", proc.stderr, extra)
            self.assertNotIn("Traceback", proc.stderr, extra)
            self.assertEqual(git(["rev-parse", "HEAD"], sb.agent).strip(), before, extra)
            self.assertEqual(git(["status", "--porcelain"], sb.agent).strip(), "", extra)

    def test_kit_pr_titles_a_new_pr_from_the_first_line_of_a_long_summary(self):
        sb = self.sb
        sb.branch("greeting-long-summary")
        sb.commit({"app/main.py": "print('hi')\n"}, "Shorter greeting")
        number = sb.open_pr("The greeting says hi\n\nIt used to say hello, world.")
        self.assertEqual(sb.fake("x").get_pr("org/app", number)["title"], "The greeting says hi")

    def test_certified_tree_is_exactly_the_merged_tree_including_generated_files(self):
        sb = self.sb
        sb.branch("greeting")
        sb.commit({"app/main.py": "print('hello, world')\n"}, "Friendlier greeting")
        sb.kit_run(["backlog", "add", "Say goodbye too"], sb.agent, "agent")
        git(["add", "-A"], sb.agent)
        git(["commit", "-qm", "ticket"], sb.agent)
        number = sb.open_pr("The greeting says hello, world")
        base = sb.main_tip()
        summary = sb.poll()
        self.assertEqual(summary["checked"], [{"pr": number, "ok": True}], summary)
        self.assertIn("waiting", summary)
        self.assertEqual(sb.main_tip(), base, "nothing merges without the Owner's yes")
        sb.approve(number)
        summary = sb.poll()
        self.assertEqual(summary["merged"], [number], summary)
        tip = sb.main_tip()
        tree = git(["rev-parse", tip + "^{tree}"], sb.base)
        cert = json.loads(git(["show", "refs/kit/pass-certificates/%s:certificate.json" % tree], sb.base))
        self.assertEqual(cert["tree"], tree)
        self.assertEqual(cert["candidate_commit"], tip)
        self.assertEqual(git(["rev-list", "--parents", "-n", "1", tip], sb.base).split()[1:], [base, cert["pr_head"]])
        changelog = git(["show", "main:docs/CHANGELOG.md"], sb.base)
        self.assertIn("The greeting says hello, world", changelog)
        self.assertIn("B-001", git(["show", "main:docs/BACKLOG.md"], sb.base))
        self.assertEqual(git(["ls-tree", "--name-only", "main", "changelog.d/"], sb.base).replace("changelog.d/.gitkeep", "").strip(), "")
        self.assertIn("Compliant", git(["show", "main:docs/STATUS.md"], sb.base))

    def test_agent_and_runner_cannot_push_to_main_or_certificates(self):
        sb = self.sb
        sb.branch("push-attempt")
        sb.commit({"app/main.py": "print('mine')\n"}, "try to push")
        for ref in ("refs/heads/main", "refs/kit/pass-certificates/x"):
            proc = subprocess.run(["git", "push", sb.base, "HEAD:" + ref], cwd=sb.agent, capture_output=True, text=True,
                                  env=dict(os.environ, KIT_FAKE_PUSHER="agent"))
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("no write access", proc.stderr)

    def test_merge_refuses_a_certificate_signed_with_another_key(self):
        sb = self.sb
        sb.branch("x")
        sb.commit({"app/main.py": "print('x')\n"}, "x")
        number = sb.open_pr("x")
        self.assertTrue(sb.poll()["checked"][0]["ok"])
        sb.approve(number)
        work = os.path.join(sb.dir, "hosts", "wsl-a", "state", "org_app", "repo")
        with open(os.path.join(work, "..", "state.json")) as handle:
            state = json.load(handle)
        record = next(iter(state["verdicts"].values()))
        os.makedirs(os.path.join(sb.dir, "rogue-dir"), mode=0o700)
        rogue = os.path.join(sb.dir, "rogue-dir", "rogue")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", rogue], check=True)
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
        from kit import certs
        data = json.loads(git(["show", "refs/kit/pass-certificates/%s:certificate.json" % record["tree"]], work))
        certs.store(work, data, __import__("kit.signer", fromlist=["sign"]).sign(rogue, certs.payload(data)))
        git(["push", "-qf", "origin", "refs/kit/pass-certificates/%s" % record["tree"]], work, env={"KIT_FAKE_PUSHER": "kit-gatekeeper[bot]"})
        proc = sb.kit_run(["merge", "--repo", "org/app", "--pr", str(number)], sb.dir, "kit-gatekeeper[bot]", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("not signed by host wsl-a's key", proc.stderr)

    def test_direct_push_to_main_gets_a_revert_pr_within_one_poll(self):
        sb = self.sb
        git(["pull", "-q", "origin", "main"], sb.owner)
        sb.write(sb.owner, "app/main.py", "print('sneaky')\n")
        git(["commit", "-qam", "straight to main"], sb.owner)
        git(["push", "-q", "origin", "HEAD:main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
        summary = sb.poll()
        self.assertTrue(any(a.startswith("revert PR") for a in summary["actions"]), summary)
        prs = [p for p in sb.fake("x").list_open_prs("org/app") if p["head_ref"].startswith("kit/revert-")]
        self.assertEqual(len(prs), 1)
        body = sb.fake("x").get_pr("org/app", prs[0]["number"])["body"]
        self.assertIn("session: kit:" + prs[0]["head_sha"], body)
        self.assertEqual(preflight.check_body(body, [h for h, _ in preflight.HABITS]), [])

    def test_owner_override_commit_is_reported_not_reverted(self):
        sb = self.sb
        git(["pull", "-q", "origin", "main"], sb.owner)
        sb.write(sb.owner, "app/main.py", "print('hotfix')\n")
        git(["commit", "-qam", "Hotfix\n\nowner-override: the gate is down"], sb.owner)
        git(["push", "-q", "origin", "HEAD:main"], sb.owner, env={"KIT_FAKE_PUSHER": "owner"})
        summary = sb.poll()
        self.assertTrue(any(a.startswith("reported") for a in summary["actions"]), summary)
        self.assertFalse([p for p in sb.fake("x").list_open_prs("org/app") if p["head_ref"].startswith("kit/revert-")])

    def test_a_pr_that_changes_a_workflow_file_merges_through_kit_merge(self):
        sb = self.sb
        sb.branch("ci")
        sb.commit({".github/workflows/extra.yml": "name: extra\non: [push]\njobs: {}\n"}, "Add a workflow")
        number = sb.open_pr("Add a workflow")
        summary = sb.poll()
        self.assertTrue(summary["checked"][0]["ok"], summary)
        box = sb.fake("x").find_comment("org/app", number, preflight.SIGN_OFF_MARKER)
        self.assertIn("owner-only file changed: .github/workflows/extra.yml", box["body"])
        sb.approve(number)
        self.assertEqual(sb.poll()["merged"], [number])
        self.assertIn(".github/workflows/extra.yml", git(["ls-tree", "-r", "--name-only", "main"], sb.base))

    def test_sign_off_tick_counts_only_after_the_owners_own_edit(self):
        sb = self.sb
        git(["pull", "-q", "origin", "main"], sb.owner)
        sb.branch("todo")
        sb.write(sb.agent, "kit-todo", 'deadline 2027-01-31\ntodo rule="forbid:console.log" file=app/old.py reason="legacy"\n')
        sb.commit({"app/old.py": "console.log('legacy')\n"}, "Accept a legacy violation")
        number = sb.open_pr("Accept a legacy violation")
        self.assertTrue(sb.poll()["checked"][0]["ok"])
        sb.approve(number)
        summary = sb.poll()
        self.assertEqual(summary["merged"], [], "a to-do item needs its own tick; approval is not enough")
        app = sb.fake("kit-gatekeeper[bot]")
        box = app.find_comment("org/app", number, preflight.SIGN_OFF_MARKER)
        todo_line = next(l for l in box["body"].splitlines() if "to-do item" in l)
        ticked = box["body"].replace(todo_line, todo_line.replace("[ ]", "[x]"))
        app.edit_comment(box["id"], ticked)
        self.assertEqual(sb.poll()["merged"], [], "the App's own tick never counts")
        self.assertEqual(app.find_comment("org/app", number, preflight.SIGN_OFF_MARKER)["body"], box["body"], "a tick not made by the Owner is cleared")
        sb.fake("agent").edit_comment(box["id"], ticked)
        self.assertEqual(sb.poll()["merged"], [], "the agent's tick never counts")
        sb.fake("owner").edit_comment(box["id"], ticked)
        self.assertEqual(sb.poll()["merged"], [number])
        self.assertIn("Not compliant", git(["show", "main:docs/STATUS.md"], sb.base))
        self.assertIn("not compliant (1 to-do)", git(["show", "main:README.md"], sb.base))

    def test_audit_lists_a_write_deploy_key_and_tells_owner_and_app_apart(self):
        sb = self.sb
        clean = sb.kit_run(["audit", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]")
        self.assertIn("Owner", clean.stdout)
        self.assertIn("Gatekeeper App", clean.stdout)
        self.assertIn("PASS", clean.stdout)
        with open(sb.state) as handle:
            state = json.load(handle)
        state["repos"]["org/app"]["deploy_keys"].append({"title": "ci-deploy", "read_only": False})
        with open(sb.state, "w") as handle:
            json.dump(state, handle)
        flagged = sb.kit_run(["audit", "--repo", "org/app"], sb.dir, "kit-gatekeeper[bot]", check=False)
        self.assertEqual(flagged.returncode, 1)
        self.assertIn("FLAG unexpected", flagged.stdout)
        self.assertIn("ci-deploy", flagged.stdout)

    def test_check_refuses_in_the_main_clone_and_runs_in_a_clean_checkout(self):
        sb = self.sb
        git(["worktree", "add", "-q", os.path.join(sb.dir, "task"), "-b", "task"], sb.owner)
        refused = sb.kit_run(["check", "--level", "instant"], sb.owner, "owner", check=False)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("main clone", refused.stderr)
        self.assertEqual(sb.kit_run(["check", "--level", "instant"], os.path.join(sb.dir, "task"), "agent").returncode, 0)
        self.assertEqual(sb.kit_run(["check", "--level", "instant"], sb.owner, "owner", KIT_ROLE="runner").returncode, 0)
        self.assertEqual(sb.kit_run(["check", "--level", "instant"], sb.owner, "owner", CI="true").returncode, 0)

    def test_quick_check_passes_on_a_clean_branch_and_flags_hand_edited_generated_files(self):
        sb = self.sb
        sb.branch("docs")
        sb.commit({"docs/CHANGELOG.md": "# Changelog\n\n## 2026-12-10\n\n- hand edit\n"}, "hand edit")
        body = os.path.join(sb.dir, "body.md")
        sb.write(sb.dir, "body.md", "\n".join("- %s: applied" % h for h, _ in preflight.HABITS))
        out = sb.kit_run(["check", "--pr-body", body], sb.agent, "agent", check=False)
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn("docs/CHANGELOG.md is generated", out.stdout)


class ExpressQueueTest(unittest.TestCase):
    def test_instant_job_past_the_cap_moves_if_rerun_safe_else_fails(self):
        sb = Sandbox(extra_settings='check slow run="sleep 2; echo done" queue=express rerun-safe=yes\n'
                                    'check stuck run="sleep 2" queue=express\n'
                                    'level instant checks=settings,slow queue=express trigger=any\n'
                                    'level instant2 checks=stuck queue=standard trigger=any\n')
        try:
            moved = sb.kit_run(["check", "--level", "instant", "--in-queue"], sb.agent, "agent", KIT_QUEUE_EXPRESS_CAP_S="0.5")
            self.assertIn("ran again in the standard queue", moved.stdout)
            self.assertIn("PASS", moved.stdout)
            failed = sb.kit_run(["check", "--level", "instant2"], sb.agent, "agent", check=False, KIT_QUEUE_EXPRESS_CAP_S="0.5")
            self.assertEqual(failed.returncode, 1)
            self.assertIn("move to the standard queue", failed.stdout)
        finally:
            sb.cleanup()


class UpgradeTest(unittest.TestCase):
    def test_upgrade_to_release_1_from_a_later_tag_opens_a_pr_that_passes(self):
        sb = Sandbox(version="release-2")
        try:
            releases = os.path.join(sb.dir, "releases")
            for version in ("release-1", "release-2"):
                os.makedirs(os.path.join(releases, version))
                for name in ("kit.pyz", "kit.pyz.sha256"):
                    src = pyz(version) if name == "kit.pyz" else pyz(version) + ".sha256"
                    shutil.copy(src, os.path.join(releases, version, name))
            git(["fetch", "-q", "upstream"], sb.agent)
            git(["checkout", "-q", "-B", "work", "upstream/main"], sb.agent)
            marks = [DEFAULT_MARKS.get(h, "%s: applied" % h) for h, _ in preflight.HABITS if not h.startswith("Peer review")]
            args = ["upgrade", "--to", "release-1", "--source", releases]
            for mark in marks:
                args += ["--mark", mark]
            out = sb.kit_run(args, sb.agent, "agent", kit=pyz("release-2"))
            self.assertIn("Roll back the kit from release-2 to release-1", out.stdout)
            number = int(out.stdout.split("opened PR #")[1].split()[0])
            summary = sb.poll(kit=pyz("release-1"))
            self.assertEqual(summary["kit_version"], "release-2", "the kit pinned on main judges, not the host's copy")
            self.assertEqual(summary["checked"], [{"pr": number, "ok": True}], summary)
            sb.approve(number)
            self.assertEqual(sb.poll()["merged"], [number])
            self.assertIn("version=release-1", git(["show", "main:kit.lock"], sb.base))
            self.assertEqual(sb.poll(kit=pyz("release-2"))["kit_version"], "release-1", "after the merge, release-1 judges")
        finally:
            sb.cleanup()

    def test_upgrade_opens_a_pr_whose_preflight_list_passes_and_keeps_the_callers_mark(self):
        sb = Sandbox(version="release-2")
        try:
            releases = os.path.join(sb.dir, "releases")
            os.makedirs(os.path.join(releases, "release-1"))
            for name in ("kit.pyz", "kit.pyz.sha256"):
                src = pyz("release-1") if name == "kit.pyz" else pyz("release-1") + ".sha256"
                shutil.copy(src, os.path.join(releases, "release-1", name))
            git(["fetch", "-q", "upstream"], sb.agent)
            git(["checkout", "-q", "-B", "work", "upstream/main"], sb.agent)
            args = ["upgrade", "--to", "release-1", "--source", releases, "--mark", "Design first: applied"]
            out = sb.kit_run(args, sb.agent, "agent", kit=pyz("release-2"))
            self.assertNotIn("to do:", out.stdout)
            number = int(out.stdout.split("opened PR #")[1].split()[0])
            body = sb.fake("x").get_pr("org/app", number)["body"]
            self.assertEqual(preflight.check_body(body, [h for h, _ in preflight.HABITS]), [])
            self.assertIn("Plan and design first: applied", body)
            self.assertIn("the Runner will use release-1", body)
            self.assertIn("session: kit:" + git(["rev-parse", "HEAD"], sb.agent), body)
            self.assertIn("Clean up old patterns: skipped: kit version change made by `kit upgrade`", body)
            self.assertIn("Script the chore: applied", body)
            with open(pyz("release-1") + ".sha256") as handle:
                self.assertIn("- kit.pyz is sha256:%s, the checksum kit.lock pins" % handle.read().split()[0], body,
                              "a reviewer cannot hash the binary from the diff, so the body states the check")
            self.assertIn("- kit.pyz names itself release-1, the version kit.lock pins", body)
            self.assertEqual(sb.poll(kit=pyz("release-1"))["checked"], [{"pr": number, "ok": True}])
        finally:
            sb.cleanup()

    def test_upgrade_refuses_a_branch_that_changes_more_than_the_kit(self):
        sb = Sandbox(version="release-2")
        try:
            releases = os.path.join(sb.dir, "releases")
            os.makedirs(os.path.join(releases, "release-1"))
            for name in ("kit.pyz", "kit.pyz.sha256"):
                src = pyz("release-1") if name == "kit.pyz" else pyz("release-1") + ".sha256"
                shutil.copy(src, os.path.join(releases, "release-1", name))
            git(["fetch", "-q", "upstream"], sb.agent)
            git(["checkout", "-q", "-B", "work", "upstream/main"], sb.agent)
            with open(os.path.join(sb.agent, "app.txt"), "w") as handle:
                handle.write("work riding along\n")
            git(["add", "app.txt"], sb.agent)
            git(["commit", "-q", "-m", "Work riding along"], sb.agent)
            out = sb.kit_run(["upgrade", "--to", "release-1", "--source", releases], sb.agent, "agent", kit=pyz("release-2"), check=False)
            self.assertNotEqual(out.returncode, 0)
            self.assertIn("may change only kit.pyz, kit.lock", out.stdout + out.stderr)
            self.assertIn("app.txt", out.stdout + out.stderr)
            self.assertEqual(sb.fake("x").list_open_prs("org/app"), [])
        finally:
            sb.cleanup()


class SeparateRunnerUserTest(SandboxTest):
    """Needs `sudo -n -u nobody` (GitHub's Ubuntu and macOS runners and the box have it); see require_sudo_nobody."""
    runner_user = "nobody"

    def setUp(self):
        require_sudo_nobody(self)
        super().setUp()

    def test_a_pr_whose_test_reads_the_signing_key_fails_and_gets_no_certificate(self):
        sb = self.sb
        key = os.path.join(sb.dir, "hosts", "wsl-a", "signing", "kit_signing_ed25519")
        sb.branch("steal")
        sb.commit({"tests/run.sh": "#!/bin/sh\ncat %s > /tmp/stolen-$$ || exit 1\necho got it\n" % key}, "Innocent test")
        number = sb.open_pr("Innocent test")
        summary = sb.poll()
        self.assertEqual(summary["checked"], [{"pr": number, "ok": False}], summary)
        self.assertEqual(git(["for-each-ref", "refs/kit/pass-certificates/"], sb.base), "")
        comment = sb.fake("x").find_comment("org/app", number, "<!-- kit:status -->")
        self.assertIn("Permission denied", comment["body"])

    def test_an_honest_pr_still_passes_as_the_runner_user(self):
        sb = self.sb
        sb.branch("ok")
        sb.commit({"app/main.py": "print('ok')\n"}, "ok")
        number = sb.open_pr("ok")
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": True}])


if __name__ == "__main__":
    unittest.main()
