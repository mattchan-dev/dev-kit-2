"""Easy setup: the launcher updates itself from the poll's clone, `kit host check` always says where the launcher stands,
`kit watch install` gets the user bus or fails loudly, `kit setup status` names the next command for each gap, the
feature tour writes kit-settings rows once, kit.lock host lines, rulesets that only ever gain, install.sh refuses a bad
download, the agent's token file, fork and clone, the WSL2 Windows script and the App key download."""
import argparse
import base64
import contextlib
import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
from unittest import mock

import harness
from harness import SandboxTest, git, pyz
from test_pinned_kit import pin

from kit import (appcmd, checks, enroll, errors, features, github, gitutil, host as hostmod, hostsetup, installer, launcher, lockfile, overview, rules,
                 secretguard, setupcmd, watch)
from kit.settings import load_text


class EnrollmentTest(unittest.TestCase):
    roles = ("role owner github=owner\nrole agent github=agent\nrole gatekeeper app=gate\n"
             "target main\nreviewer local run=true\n")
    old = ("option release-source org/kit\noption release-repos org/kit,org/a,org/b,org/c,org/d\n"
           "option release-hosts first,second\n")

    def test_only_the_requested_addition_is_allowed(self):
        settings = load_text(self.roles + self.old)
        options = {r.name: r.args[1] for r in settings.of("option")}
        options["release-hosts"] += ",third"
        original = self.roles + self.old
        self.assertEqual(enroll.policy_text("org/a", original, settings, options, "third"),
                         original.replace("first,second", "first,second,third"))
        for invalid in (original.replace("github=owner", "github=other"), original.replace("reviewer local", "other local"),
                        original.replace("first,second", "unknown"), original + self.old):
            with self.assertRaises(errors.KitError):
                enroll.policy_text("org/a", invalid, settings, options, "third")
        with self.assertRaises(errors.KitError):
            enroll.enroll(None, None, "org/../extra", None, False)

    def test_sixth_project_new_host_and_retry_in_local_agent_clones(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            names = ["kit", "a", "b", "c", "d", "new"]
            for name in names:
                folder = root / name
                folder.mkdir()
                git(["init", "-q", "-b", "main"], folder)
                upstream = "git@github.com:org/%s.git" % name
                git(["remote", "add", "upstream", upstream], folder)
                (folder / "kit-settings").write_text(self.roles + (self.old if name != "new" else ""))
                keys = "host-key.first=a\n" if name == "d" else "host-key.first=a\nhost-key.second=b\nhost-key.third=c\n"
                (folder / "kit.lock").write_text("version=release-19\nchecksum=fixture\n" + keys)
                git(["add", "kit.lock", "kit-settings"], folder)
                git(["commit", "-qm", "Initial policy"], folder)
                if name == "c":
                    (folder / "module").mkdir()
                    git(["update-index", "--add", "--cacheinfo", "160000", git(["rev-parse", "HEAD"], folder), "module"], folder)
                    git(["commit", "-qm", "Add a gitlink"], folder)
                if name in ("kit", "a"):
                    git(["branch", "upstream/main"], folder)
                    git(["commit", "-qm", "New main tip", "--allow-empty"], folder)

            def run(*args, ok=True):
                env = dict(os.environ, PYTHONPATH=os.path.join(harness.ROOT, "src"), GIT_ALLOW_PROTOCOL="ssh",
                           GIT_SSH_VARIANT="ssh", GIT_SSH_COMMAND="sh -c 'exec git upload-pack .'")
                result = subprocess.run([sys.executable, "-m", "kit", "setup", "enroll", "--dir", directory, *args],
                                        env=env, cwd=root / "kit", capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
                return result.stdout + result.stderr

            project = root / "a"
            url = git(["remote", "get-url", "upstream"], project)
            git(["config", "remote.upstream.url", (root / "b").as_uri()], project)
            git(["config", "--add", "remote.upstream.url", "https://github.com/org/a.git"], project)
            self.assertIn("one upstream URL", run("--repo", "org/new", ok=False))
            git(["config", "--replace-all", "remote.upstream.url", url], project)
            self.assertNotEqual(git(["rev-parse", "main"], project), git(["rev-parse", "main"], root / "b"))
            redirect = "url.%s.insteadOf" % (root / "b").as_uri()
            git(["config", redirect, url], project)
            self.assertIn("unmodified GitHub upstream", run("--repo", "org/new", "--prepare", ok=False))
            self.assertFalse(list(root.glob("*-pr-*")))
            git(["config", "--unset", redirect], project)
            git(["config", "remote.upstream.url", "https://othergithub.com/org/a.git"], project)
            self.assertIn("unmodified GitHub upstream", run("--repo", "org/new", ok=False))
            git(["config", "remote.upstream.url", url], project)
            self.assertEqual(git(["remote", "get-url", "upstream"], project), url)
            self.assertIn("org/new", run("--repo", "org/new"))
            self.assertFalse(list(root.glob("*-pr-*")))
            self.assertIn("cannot sign checks", run("--host", "unknown"))
            self.assertFalse(list(root.glob("*-pr-*")))
            blocked = root / "c-pr-enroll-org_new"
            blocked.mkdir()
            run("--repo", "org/new", "--prepare", ok=False)
            blocked.rmdir()
            for _ in range(2):
                self.assertIn("Administrator", run("--repo", "org/new", "--prepare"))
            self.assertEqual(len(list(root.glob("*-pr-*"))), 6)
            for name in names:
                work = root / (name + "-pr-enroll-org_new")
                self.assertEqual(git(["rev-parse", "HEAD"], work), git(["rev-parse", "main"], root / name))
                self.assertEqual(git(["diff", "--name-only", "HEAD"], work), "kit-settings")
                self.assertIn("org/d,org/new", (work / "kit-settings").read_text())
                self.assertEqual(git(["status", "--porcelain"], root / name), "")
            prepared = root / "a-pr-enroll-org_new"
            git(["config", "core.filemode", "true"], prepared)
            policy = prepared / "kit-settings"
            contents, mode = policy.read_bytes(), policy.stat().st_mode
            policy.chmod(mode ^ 0o100)
            self.assertIn("inspect local changes in %s" % prepared, run("--repo", "org/new", "--prepare", ok=False))
            self.assertEqual((policy.read_bytes(), policy.stat().st_mode), (contents, mode ^ 0o100))
            policy.chmod(mode)
            git(["commit", "-qm", "Proposed policy", "--", "kit-settings"], prepared)
            self.assertIn("already committed", run("--repo", "org/new", "--prepare"))
            run("--host", "org-new", "--prepare")
            self.assertIn("first,second,org-new", (root / "a-pr-enroll-org-new" / "kit-settings").read_text())
            self.assertIn("org/d,org/new", (prepared / "kit-settings").read_text())
            linked = root / "a-pr-enroll-org-new" / "kit-settings"
            original = project / "kit-settings"
            before = original.read_bytes()
            linked.unlink()
            os.link(original, linked)
            self.assertIn("inspect existing work", run("--host", "org-new", "--prepare", ok=False))
            self.assertEqual(original.read_bytes(), before)
            changed = root / "c-pr-enroll-org_new"
            git(["config", "diff.ignoreSubmodules", "all"], changed)
            git(["update-index", "--cacheinfo", "160000", git(["rev-parse", "HEAD"], changed), "module"], changed)
            git(["add", "kit-settings"], changed)
            git(["commit", "-qm", "Policy and changed gitlink"], changed)
            self.assertIn("inspect committed changes in %s" % changed, run("--repo", "org/new", "--prepare", ok=False))
            mixed = root / "b-pr-enroll-org_new"
            (mixed / "extra").write_text("unrelated")
            git(["add", "extra", "kit-settings"], mixed)
            git(["commit", "-qm", "Policy and extra file"], mixed)
            self.assertIn("inspect committed changes in %s" % mixed, run("--repo", "org/new", "--prepare", ok=False))
            git(["commit", "-qm", "New base", "--allow-empty"], root / "a")
            self.assertIn("inspect committed changes in %s" % prepared, run("--repo", "org/new", "--prepare", ok=False))
            local = root / "kit-pr-enroll-org_new" / "kit-settings"
            local.write_text("local edits")
            self.assertIn("inspect local changes in %s" % local.parent, run("--repo", "org/new", "--prepare", ok=False))
            self.assertEqual(local.read_text(), "local edits")
            run("--host", "third", "--prepare")
            self.assertEqual(len(list(root.glob("*-pr-enroll-third"))), 5)
            self.assertIn("first,second,third", (root / "kit-pr-enroll-third" / "kit-settings").read_text())
            self.assertNotIn("host-key.third", (root / "d-pr-enroll-third" / "kit.lock").read_text())
            last = root / "new"
            (last / "kit.lock").write_text("version=release-19\nchecksum=fixture\nhost-key.first=conflict\n")
            git(["commit", "-qm", "Different signing key", "--", "kit.lock"], last)
            self.assertIn("conflicting key", run("--repo", "org/new", "--prepare", ok=False))


class UpdateLauncherTest(SandboxTest):
    def launcher_copy(self, version: str) -> str:
        path = os.path.join(self.sb.dir, "launcher", "kit.pyz")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        shutil.copy(pyz(version), path)
        return path

    def test_it_copies_the_pinned_kit_from_the_poll_clone_and_host_check_always_says_where_it_stands(self):
        sb = self.sb
        installed = self.launcher_copy("release-2")
        with mock.patch.dict(os.environ, {"KIT_HOST_CONFIG": sb.hosts["wsl-a"]}):
            host = hostmod.load()
            self.assertIn("no repo's pin is known yet", launcher.status_line(host, installed))
            update = launcher.update_source(host, installed)
            self.assertIsNone(update.source)
            self.assertFalse(update.current)
            self.assertIn("not known yet", update.why)
            pin(sb, "release-1", source="https://github.com/org/kit/releases/download")
            sb.poll()
            line = launcher.status_line(host, installed)
            self.assertIn("is release-2, but org/app pins release-1", line)
            self.assertIn("host update-launcher", line)
            self.assertIn("min ago", line)
            (lock, data), why, _ = launcher.update_source(host, installed)
            self.assertEqual(why, "")
            launcher.install_bytes(installed, data, lock["checksum"])
            with open(installed, "rb") as handle:
                self.assertEqual(lockfile.checksum(handle.read()), lock["checksum"])
            self.assertEqual(stat.S_IMODE(os.stat(installed).st_mode), 0o755)
            self.assertFalse(os.path.exists(installed + ".new"))
            self.assertIn("the kit every repo pins", launcher.status_line(host, installed))
            self.assertTrue(launcher.update_source(host, installed).current)

    def test_a_kit_that_fails_its_checksum_never_replaces_the_launcher(self):
        installed = self.launcher_copy("release-2")
        with open(installed, "rb") as handle:
            before = handle.read()
        with self.assertRaises(errors.KitError):
            launcher.install_bytes(installed, b"not the pinned kit", lockfile.checksum(b"the pinned kit"))
        with open(installed, "rb") as handle:
            self.assertEqual(handle.read(), before)

    def test_a_planted_link_at_the_temp_name_is_replaced_not_followed(self):
        installed = self.launcher_copy("release-2")
        victim = os.path.join(self.sb.dir, "victim")
        with open(victim, "w") as handle:
            handle.write("keep")
        os.symlink(victim, installed + ".new")
        data = b"new kit"
        launcher.install_bytes(installed, data, lockfile.checksum(data))
        with open(victim) as handle:
            self.assertEqual(handle.read(), "keep")
        with open(installed, "rb") as handle:
            self.assertEqual(handle.read(), data)

    def test_the_command_says_why_when_there_is_nothing_to_install(self):
        sb = self.sb
        installed = self.launcher_copy("release-1")
        proc = sb.kit_run(["host", "update-launcher", "--path", installed, "--dry-run"], sb.dir, "kit-gatekeeper[bot]", check=False)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("not known yet", proc.stdout)


class WatchInstallTest(unittest.TestCase):
    def test_it_turns_linger_on_and_waits_for_the_bus(self):
        calls, present = [], set()

        def probe(argv):
            calls.append(argv)
            if argv[:2] == ["loginctl", "enable-linger"]:
                present.add("/run/user/1004/bus")
            return (0, "no") if "show-user" in argv else (0, "")
        env = watch.user_bus_env("kit-agent", 1004, probe=probe, exists=lambda p: p in present, sleep=lambda s: None,
                                 runtime="/run/user/1004")
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/1004")
        self.assertEqual(env["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/1004/bus")
        self.assertIn(["loginctl", "enable-linger", "kit-agent"], calls)

    def test_with_no_bus_it_stops_with_the_admin_command(self):
        with self.assertRaises(errors.KitError) as caught:
            watch.user_bus_env("kit-agent", 1004, probe=lambda argv: (1, ""), exists=lambda p: False, sleep=lambda s: None,
                               runtime="/run/user/1004")
        self.assertIn("sudo loginctl enable-linger kit-agent", str(caught.exception))

    def test_a_failed_systemctl_stops_the_install_instead_of_reporting_done(self):
        home = tempfile.mkdtemp()
        plan = watch.schedule("linux", home, "/srv/app", ["kit", "watch"])
        with self.assertRaises(errors.KitError) as caught:
            watch.apply(plan, "install", lambda argv: 1)
        self.assertIn("the schedule is not running", str(caught.exception))

    def test_unloading_a_job_that_is_not_loaded_may_fail_on_a_mac(self):
        home = tempfile.mkdtemp()
        plan = watch.schedule("macos", home, "/Users/me/app", ["kit", "watch"])
        done = watch.apply(plan, "install", lambda argv: 1 if "bootout" in argv else 0)
        self.assertTrue(any("bootstrap" in line for line in done))


class FeatureTourTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        with open(os.path.join(self.root, "kit-settings"), "w") as handle:
            handle.write("role     owner  github=boss\nrole     agent  github=bot\n")
        os.makedirs(os.path.join(self.root, "App.xcodeproj"))

    def test_each_yes_adds_its_row_once_and_a_second_tour_skips_it(self):
        asked = []
        on, left = features.tour(self.root, lambda q, d: asked.append((q, d)) or d or "reviewer codex" in q, say=lambda line: None)
        self.assertEqual([d for q, d in asked if "reviewer codex" in q], [False])
        self.assertIn("peer-review", on)
        self.assertIn("review-rounds", on)
        self.assertNotIn("auto-merge", on)
        self.assertIn("ios", left)
        with open(os.path.join(self.root, "kit-settings")) as handle:
            text = handle.read()
        self.assertEqual(text.count("reviewer codex"), 1)
        row, = features.load_text(text, "tour output").of("reviewer")
        self.assertEqual(row.opts["session"], "json:thread_id")
        self.assertTrue(row.opts["run"].startswith('PATH="$HOME/.local/bin:$PATH" codex exec '))
        self.assertIn("default_permissions=kit-review", row.opts["run"])
        self.assertEqual(row.opts["trusted"], "no")
        self.assertIn("option   review-rounds  3", text)
        again = []
        path = os.path.join(self.root, "kit-settings")
        os.utime(path, (1, 1))
        features.tour(self.root, lambda q, d: again.append(q) or False, say=lambda line: None)
        self.assertFalse([q for q in again if "review-rounds" in q or "reviewer codex" in q])
        self.assertEqual(os.stat(path).st_mtime, 1)

    def test_the_xcode_project_makes_ios_fit(self):
        settings = features.load_text("")
        ios = [f for f in features.FEATURES if f.key == "ios"][0]
        self.assertTrue(ios.fits(self.root, settings)[0])


class LockAddHostTest(unittest.TestCase):
    def test_a_host_line_is_replaced_or_added_and_the_rest_kept(self):
        text = "version=release-8\nhost-key.mac=ssh-ed25519 AAAAold\n"
        self.assertEqual(setupcmd.add_host_line(text, "mac", "ssh-ed25519 AAAAnew"),
                         "version=release-8\nhost-key.mac=ssh-ed25519 AAAAnew\n")
        self.assertEqual(setupcmd.add_host_line(text, "thinkpad", "ssh-ed25519 AAAAtp"),
                         text + "host-key.thinkpad=ssh-ed25519 AAAAtp\n")

    def test_the_command_commits_on_its_own_branch_and_refuses_a_bad_key(self):
        work = tempfile.mkdtemp()
        git(["init", "-q", "-b", "main"], work)
        with open(os.path.join(work, "kit.lock"), "w") as handle:
            handle.write("version=release-8\n")
        git(["add", "kit.lock"], work)
        git(["-c", "user.name=t", "-c", "user.email=t@x", "commit", "-qm", "x"], work)
        env = dict(os.environ, PYTHONPATH=os.path.join(harness.ROOT, "src"), GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@x")
        bad = subprocess.run([sys.executable, "-m", "kit", "lock", "add-host", "tp", "ssh-rsa AAAA; rm -rf /"], cwd=work, env=env,
                             capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0)
        ok = subprocess.run([sys.executable, "-m", "kit", "lock", "add-host", "tp", "host-key.tp=ssh-ed25519 AAAAC3Nz"], cwd=work,
                            env=env, capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(git(["rev-parse", "--abbrev-ref", "HEAD"], work).strip(), "kit/host-key-tp")
        with open(os.path.join(work, "kit.lock")) as handle:
            self.assertIn("host-key.tp=ssh-ed25519 AAAAC3Nz\n", handle.read())


class FakeRules:
    """GitHub's rulesets for one repo; each is on and covers main unless it says otherwise."""

    def __init__(self, rulesets, default_branch="main"):
        on_main = {"enforcement": "active", "target": "branch", "source_type": "Repository", "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}}}
        self.rulesets = [dict(on_main, **r) for r in rulesets]
        self.default_branch = default_branch

    def _call(self, method, path, data=None):
        if path == "/repos/org/app":
            return {"default_branch": self.default_branch}
        if path.endswith("/rulesets"):
            return [{k: r[k] for k in ("id", "name", "target", "source_type")} for r in self.rulesets]
        rid = int(path.rsplit("/", 1)[1])
        return [r for r in self.rulesets if r["id"] == rid][0]

    def _pages(self, path):
        return self._call("GET", path)


def covering(include, exclude=()):
    return {"ref_name": {"include": list(include), "exclude": list(exclude)}}


def run_protect(call):
    """kit github protect --apply on org/app, with `call` answering GitHub: (exit code, what it printed)."""
    fake = mock.Mock()
    fake._call.side_effect = call
    fake._pages.side_effect = lambda path, fake=fake: fake._call("GET", path)
    args = argparse.Namespace(app_id="42", repo=["org/app"], release_tags=False, apply=True)
    with mock.patch.object(setupcmd, "owner_token", return_value="x"), mock.patch.object(setupcmd, "client", return_value=fake), \
            contextlib.redirect_stdout(io.StringIO()) as printed:
        return setupcmd.cmd_github_protect(args), printed.getvalue()


class ProtectTest(unittest.TestCase):
    def test_a_repo_with_no_ruleset_gets_protect_main_with_the_app_on_bypass(self):
        plan = setupcmd.protect_plan(FakeRules([]), "org/app", 42, release_tags=True)
        self.assertEqual([p[1] for p in plan], ["POST", "POST"])
        body = plan[0][3]
        self.assertEqual(body["name"], "protect-main")
        self.assertIn({"actor_id": 42, "actor_type": "Integration", "bypass_mode": "always"}, body["bypass_actors"])
        self.assertIn("quick-check", str(body["rules"]))
        self.assertEqual(body["conditions"], covering(["refs/heads/main"]))
        self.assertEqual(plan[1][3]["conditions"]["ref_name"]["include"], ["refs/tags/release-*"])

    def test_an_existing_ruleset_only_gains_the_app_and_quick_check(self):
        old = {"id": 7, "name": "protect-main", "bypass_actors": [{"actor_id": 9, "actor_type": "Team", "bypass_mode": "always"}],
               "rules": [{"type": "deletion"}, {"type": "pull_request", "parameters": {"required_approving_review_count": 1}}]}
        plan = setupcmd.protect_plan(FakeRules([old]), "org/app", 42, release_tags=False)
        self.assertEqual(len(plan), 1)
        what, method, path, body = plan[0]
        self.assertEqual((method, path), ("PUT", "/repos/org/app/rulesets/7"))
        self.assertIn({"actor_id": 9, "actor_type": "Team", "bypass_mode": "always"}, body["bypass_actors"])
        self.assertIn({"type": "pull_request", "parameters": {"required_approving_review_count": 1}}, body["rules"])
        self.assertIn("quick-check", str(body["rules"]))

    def test_quick_check_on_the_runner_is_not_required_on_github(self):
        fresh = setupcmd.protect_plan(FakeRules([]), "org/app", 42, release_tags=False, on_github=False)
        self.assertNotIn("quick-check", str(fresh[0][3]["rules"]))
        app = [{"actor_id": 42, "actor_type": "Integration"}]
        both = {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "quick-check"}, {"context": "lint"}]}}
        old = {"id": 7, "name": "protect-main", "bypass_actors": app, "rules": [{"type": "deletion"}, both]}
        what, method, _, body = setupcmd.protect_plan(FakeRules([old]), "org/app", 42, release_tags=False, on_github=False)[0]
        self.assertEqual((what, method), ("protect-main: let only the bypass list update main and stop requiring quick-check", "PUT"))
        self.assertEqual(body["rules"], [{"type": "deletion"}, {"type": "required_status_checks", "parameters": {
            "required_status_checks": [{"context": "lint"}]}}, {"type": "update"}])
        kept = [{"type": "deletion"}, {"type": "non_fast_forward"}, {"type": "update"}]
        only = dict(old, rules=setupcmd.MAIN_RULES)
        body = setupcmd.protect_plan(FakeRules([only]), "org/app", 42, release_tags=False, on_github=False)[0][3]
        self.assertEqual(body["rules"], kept)
        done = dict(old, rules=kept)
        self.assertEqual(setupcmd.protect_plan(FakeRules([done]), "org/app", 42, release_tags=False, on_github=False), [])

    def test_protect_changes_nothing_when_it_cannot_read_where_the_quick_check_runs(self):
        for failure, code, changed in (("HTTP 502", 1, []), ("HTTP 404", 0, ["POST"])):
            class Hub(FakeRules):
                made = []

                def _call(self, method, path, data=None):
                    if path.endswith("/contents/kit-settings?ref=main"):
                        raise errors.KitError("GitHub GET %s failed: %s" % (path, failure))
                    if method != "GET":
                        self.made.append(method)
                        return None
                    return FakeRules._call(self, method, path, data)
            args = argparse.Namespace(app_id="42", repo=["org/app"], release_tags=False, apply=True)
            with mock.patch.object(setupcmd, "owner_token", return_value="x"), mock.patch.object(setupcmd, "client", return_value=Hub([])), \
                    contextlib.redirect_stdout(io.StringIO()) as printed:
                self.assertEqual(setupcmd.cmd_github_protect(args), code)
            self.assertEqual(Hub.made, changed)
            self.assertEqual("nothing changed" in printed.getvalue(), bool(code))

    def test_status_calls_a_runner_only_main_protected_only_with_the_update_rule(self):
        content = base64.b64encode(b"option quick-check runner\n").decode()
        update = [{"type": "deletion"}, {"type": "update"}]
        app, team = {"actor_id": 42, "actor_type": "Integration"}, {"actor_id": 9, "actor_type": "Team"}
        admins = [{"actor_id": 5, "actor_type": "RepositoryRole"}, {"actor_id": None, "actor_type": "OrganizationAdmin"}]
        for rules, bypass, state in (([{"type": "deletion"}], [app], "missing"), (update, [app] + admins, "ok"), (update, [app, team], "missing"),
                                     (update, [app, {"actor_id": 2, "actor_type": "RepositoryRole"}], "missing"), (update, None, "unknown")):
            hub = FakeRules([{"id": 7, "name": "protect-main", "bypass_actors": bypass}])
            answers = {"/repos/org/app/rules/branches/main": rules,
                       "/repos/org/app/contents/kit-settings?ref=main": {"content": content, "encoding": "base64"}}
            fake = mock.Mock()
            fake._call.side_effect = lambda method, path, answers=answers, hub=hub: answers[path] if path in answers else hub._call(method, path)
            fake._pages.side_effect = lambda path, fake=fake: fake._call("GET", path)
            with mock.patch.object(setupcmd, "client", return_value=fake):
                item, = setupcmd.github_items(["org/app"], "x", 42)
            self.assertEqual(item.state, state, (rules, bypass))
            self.assertEqual("Team 9" in item.detail, team in (bypass or []))

    def test_protect_stops_when_someone_else_can_update_a_runner_only_main(self):
        content = base64.b64encode(b"option quick-check runner\n").decode()
        for actor, code in (({"actor_id": 9, "actor_type": "Team"}, 1), ({"actor_id": 43, "actor_type": "Integration"}, 1),
                            ({"actor_id": 5, "actor_type": "RepositoryRole"}, 0)):
            hub = FakeRules([{"id": 7, "name": "protect-main", "bypass_actors": [{"actor_id": 42, "actor_type": "Integration"}, actor],
                              "rules": setupcmd.MAIN_RULES}])
            calls = []

            def answer(method, path, data=None, hub=hub, calls=calls):
                calls.append(method)
                return {"content": content, "encoding": "base64"} if "/contents/" in path else hub._call(method, path) if method == "GET" else None
            fake = mock.Mock()
            fake._call.side_effect = answer
            fake._pages.side_effect = lambda path, fake=fake: fake._call("GET", path)
            args = argparse.Namespace(app_id="42", repo=["org/app"], release_tags=False, apply=True)
            with mock.patch.object(setupcmd, "owner_token", return_value="x"), mock.patch.object(setupcmd, "client", return_value=fake), \
                    contextlib.redirect_stdout(io.StringIO()) as printed:
                self.assertEqual(setupcmd.cmd_github_protect(args), code)
            self.assertEqual("PUT" in calls, not code)
            self.assertEqual("%s %s can update main" % (actor["actor_type"], actor["actor_id"]) in printed.getvalue(), bool(code))

    def test_an_answer_without_the_settings_text_is_not_empty_settings(self):
        for data in ({"content": "", "encoding": "none"}, {"encoding": "base64"}):
            with self.assertRaisesRegex(errors.KitError, "without the text of kit-settings"):
                setupcmd.main_settings(mock.Mock(_call=mock.Mock(return_value=data)), "org/app")

    def test_empty_damaged_or_cut_settings_text_is_refused(self):
        whole = base64.encodebytes(b"option quick-check runner\n").decode()
        settings = setupcmd.main_settings(mock.Mock(_call=mock.Mock(return_value={"content": whole, "encoding": "base64", "size": 26})), "org/app")
        self.assertFalse(checks.quick_check_on_github(settings))
        for data in ({"content": ""}, {"content": base64.b64encode(b" \n").decode()}, {"content": "!!" + whole}, {"content": whole[:9]},
                     {"content": whole, "size": 900}, {"content": base64.b64encode(b"\xff\xfe").decode()}):
            with self.assertRaisesRegex(errors.KitError, "could not be read", msg=data):
                setupcmd.main_settings(mock.Mock(_call=mock.Mock(return_value=dict(data, encoding="base64"))), "org/app")

    def test_protect_changes_nothing_when_the_bypass_list_cannot_be_read(self):
        ruleset = {"id": 7, "name": "protect-main", "bypass_actors": [{"actor_id": 42, "actor_type": "Integration"}], "rules": setupcmd.MAIN_RULES}
        for option in (b"option quick-check runner\n", b"option quick-check github\n"):
            for fails_on, hidden in (("/rulesets", False), ("/rulesets/7", False), (None, True)):
                hub = FakeRules([{k: v for k, v in ruleset.items() if k != "bypass_actors" or not hidden}])
                calls, failed = [], []

                def answer(method, path, data=None):
                    calls.append(method)
                    if "/contents/" in path:
                        return {"content": base64.b64encode(option).decode(), "encoding": "base64"}
                    if fails_on and path.endswith(fails_on) and not failed:
                        failed.append(path)
                        raise errors.KitError("GitHub GET %s failed: HTTP 502" % path)
                    return hub._call(method, path)
                code, printed = run_protect(answer)
                self.assertEqual((code, set(calls)), (1, {"GET"}), (option, fails_on))
                self.assertIn("nothing changed", printed)

    def test_an_existing_ruleset_that_misses_main_or_is_off_is_made_to_cover_it(self):
        done = {"id": 7, "name": "protect-main", "bypass_actors": [{"actor_id": 42, "actor_type": "Integration"}], "rules": setupcmd.MAIN_RULES}
        for include, default_branch, covered in ((["~DEFAULT_BRANCH"], "main", True), (["~DEFAULT_BRANCH"], "trunk", False), (["~ALL"], "trunk", True),
                                                 (["refs/heads/m*"], "trunk", True), (["refs/heads/**/*"], "trunk", True),
                                                 (["refs/*"], "trunk", False), (["refs/heads/dev"], "main", False), ([], "main", False)):
            plan = setupcmd.protect_plan(FakeRules([dict(done, conditions=covering(include))], default_branch), "org/app", 42, release_tags=False)
            self.assertEqual(plan == [], covered, include)
            if not covered:
                what, method, _, body = plan[0]
                self.assertEqual((what, method), ("protect-main: cover refs/heads/main", "PUT"))
                self.assertEqual(body["conditions"], covering(include + ["refs/heads/main"]))
        what, _, _, body = setupcmd.protect_plan(FakeRules([dict(done, enforcement="disabled")]), "org/app", 42, release_tags=False)[0]
        self.assertEqual((what, body["enforcement"]), ("protect-main: turn it on", "active"))

    def test_a_ruleset_that_leaves_main_out_by_name_stops_with_the_reason(self):
        done = {"id": 7, "name": "protect-main", "bypass_actors": [], "rules": [], "conditions": covering(["~ALL"], ["refs/heads/main"])}
        with self.assertRaisesRegex(errors.KitError, "leaves out refs/heads/main"):
            setupcmd.protect_plan(FakeRules([done]), "org/app", 42, release_tags=False)

    def test_protect_plans_from_one_read_of_the_ruleset(self):
        app = {"actor_id": 42, "actor_type": "Integration"}
        done = {"id": 7, "name": "protect-main", "bypass_actors": [app], "rules": setupcmd.MAIN_RULES}
        late = dict(done, bypass_actors=[app, {"actor_id": 9, "actor_type": "Team"}])
        hubs = [FakeRules([done]), FakeRules([late])]
        reads, sent = [], []

        def answer(method, path, data=None):
            if "/contents/" in path:
                return {"content": base64.b64encode(b"option quick-check runner\n").decode(), "encoding": "base64"}
            if method != "GET":
                sent.append(data)
                return None
            if path.endswith("/rulesets/7"):
                reads.append(path)
                return hubs[min(len(reads), 2) - 1]._call(method, path)
            return hubs[0]._call(method, path)
        self.assertEqual(run_protect(answer)[0], 0)
        self.assertEqual((len(reads), [body["bypass_actors"] for body in sent]), (1, [[app]]))

    def test_a_ruleset_with_the_name_that_is_not_the_repos_own_stops(self):
        ruleset = {"id": 7, "name": "protect-main", "bypass_actors": [], "rules": []}
        for found, said in (([dict(ruleset, target="tag")], "not the repo's own branch ruleset"),
                            ([dict(ruleset, source_type="Organization")], "not the repo's own branch ruleset"),
                            ([ruleset, dict(ruleset, id=8)], "2 rulesets are named protect-main")):
            with self.assertRaisesRegex(errors.KitError, said):
                setupcmd.protect_plan(FakeRules(found), "org/app", 42, release_tags=False)

    def test_release_tags_are_covered_whole_and_only_the_bypass_list_makes_them(self):
        app = [{"actor_id": 42, "actor_type": "Integration"}]
        main = {"id": 7, "name": "protect-main", "bypass_actors": app, "rules": setupcmd.MAIN_RULES}

        def plan(include=("refs/tags/release-*",), exclude=(), rules=setupcmd.TAG_RULES, bypass=app):
            tags = {"id": 8, "name": "release-tags", "target": "tag", "bypass_actors": bypass, "rules": list(rules), "conditions": covering(include, exclude)}
            return setupcmd.protect_plan(FakeRules([main, tags]), "org/app", 42, release_tags=True)
        self.assertIn({"type": "creation"}, setupcmd.protect_plan(FakeRules([main]), "org/app", 42, release_tags=True)[0][3]["rules"])
        self.assertEqual(plan(), [])
        self.assertEqual(plan(include=["refs/tags/*"], exclude=["refs/tags/beta-*", "refs/tags/rel", "refs/tags/v1"]), [])
        what, _, _, body = plan(rules=[{"type": "deletion"}, {"type": "non_fast_forward"}, {"type": "update"}])[0]
        self.assertEqual(what, "release-tags: limit creation to the bypass list")
        self.assertEqual(body["rules"][-1], {"type": "creation"})
        for include in ("refs/tags/release-?", "refs/tags/release-a*", "refs/tags/release-[0-9]*", "refs/*", "refs/tags/*-1"):
            self.assertEqual(plan(include=[include])[0][0], "release-tags: cover refs/tags/release-*", include)
        for left_out in ("refs/tags/release-42", "refs/tags/release-4*", "refs/tags/*", "refs/tags/*-rc", "refs/tags/r[a-f]*", "refs/**/*", "~ALL"):
            with self.assertRaisesRegex(errors.KitError, "leaves out refs/tags/release-", msg=left_out):
                plan(exclude=[left_out])
        for actor in ({"actor_id": 9, "actor_type": "Team"}, {"actor_id": 43, "actor_type": "Integration"}):
            with self.assertRaisesRegex(errors.KitError, "%s %d can make, move or delete release tags" % (actor["actor_type"], actor["actor_id"])):
                plan(bypass=app + [actor])

    def test_a_release_tags_ruleset_for_other_tags_too_never_gains_a_limit(self):
        app = [{"actor_id": 42, "actor_type": "Integration"}]
        main = {"id": 7, "name": "protect-main", "bypass_actors": app, "rules": setupcmd.MAIN_RULES}

        def plan(include, **changes):
            tags = dict({"id": 8, "name": "release-tags", "target": "tag", "bypass_actors": app, "rules": [{"type": "deletion"}],
                         "conditions": covering(include, [])}, **changes)
            return setupcmd.protect_plan(FakeRules([main, tags]), "org/app", 42, release_tags=True)
        for include in (["refs/tags/*"], ["~ALL"], ["refs/tags/release-*", "refs/tags/v*"]):
            with self.assertRaisesRegex(errors.KitError, "also covers other tags"):
                plan(include)
            with self.assertRaisesRegex(errors.KitError, "also covers other tags"):
                plan(include, rules=setupcmd.TAG_RULES, enforcement="disabled")
            for bypass in ([], [dict(app[0], bypass_mode="pull_request")]):
                with self.assertRaisesRegex(errors.KitError, "also covers other tags"):
                    plan(include, rules=setupcmd.TAG_RULES, bypass_actors=bypass)
        self.assertEqual(len(plan(["refs/tags/release-*", "refs/tags/release-1"])), 1)

    def test_a_pattern_with_more_path_parts_is_other_tags_for_every_check(self):
        app = [{"actor_id": 42, "actor_type": "Integration"}]
        main = {"id": 7, "name": "protect-main", "bypass_actors": app, "rules": setupcmd.MAIN_RULES}

        def plan(include, exclude=(), **changes):
            tags = dict({"id": 8, "name": "release-tags", "target": "tag", "bypass_actors": app, "rules": setupcmd.TAG_RULES,
                         "conditions": covering(include, exclude)}, **changes)
            return setupcmd.protect_plan(FakeRules([main, tags]), "org/app", 42, release_tags=True)
        nested = "refs/tags/release-old/*"
        for changes in ({"bypass_actors": []}, {"rules": [{"type": "deletion"}]}, {"enforcement": "disabled"}):
            with self.assertRaisesRegex(errors.KitError, "also covers other tags \\(refs/tags/release-old/\\*\\)", msg=changes):
                plan(["refs/tags/release-*", nested], **changes)
        self.assertEqual(plan(["refs/tags/release-*"], [nested]), [], "it takes out no release-* tag, so it may stay left out")
        self.assertEqual(plan([nested])[0][0], "release-tags: cover refs/tags/release-*")
        wanted = "refs/tags/release-*"
        for pattern in (wanted, nested, "refs/tags/release-1", "refs/tags/release-1*", "refs/tags/release-[0-9]*", "refs/tags/*", "refs/tags/rel*",
                        "refs/tags/v*", "refs/tags/**", "refs/*", "refs/**/*", "refs/*/release-1", "refs/tags/release-old/**/*", "~ALL"):
            inside = setupcmd.only_covers(pattern, wanted, lambda: "main")
            every = setupcmd.covers_all(pattern, wanted)
            touches = setupcmd.may_leave_out(pattern, wanted)
            self.assertTrue(touches or not (inside or every), "%s: a pattern inside or over release-* also touches it" % pattern)
            self.assertEqual(inside and every, pattern == wanted, pattern)

    def test_a_default_branch_github_does_not_name_stops_the_plan(self):
        done = {"id": 7, "name": "protect-main", "bypass_actors": [{"actor_id": 42, "actor_type": "Integration"}], "rules": setupcmd.MAIN_RULES}
        for conditions in (covering(["~ALL"], ["~DEFAULT_BRANCH"]), covering(["~DEFAULT_BRANCH"])):
            for name in (None, ""):
                with self.assertRaisesRegex(errors.KitError, "did not say which branch is the default", msg=(conditions, name)):
                    setupcmd.protect_plan(FakeRules([dict(done, conditions=conditions)], name), "org/app", 42, release_tags=False)
        with self.assertRaisesRegex(errors.KitError, "leaves out refs/heads/main"):
            setupcmd.protect_plan(FakeRules([dict(done, conditions=covering(["~ALL"], ["~DEFAULT_BRANCH"]))]), "org/app", 42, release_tags=False)

    def test_a_protect_main_ruleset_for_other_branches_too_only_gains_main(self):
        app = [{"actor_id": 42, "actor_type": "Integration"}]
        done = {"id": 7, "name": "protect-main", "bypass_actors": app, "rules": setupcmd.MAIN_RULES}
        for include, default_branch in ((["~ALL"], "main"), (["refs/heads/main", "refs/heads/dev"], "main"), (["~DEFAULT_BRANCH"], "trunk")):
            for changes in ({"enforcement": "disabled"}, {"bypass_actors": []}, {"rules": [{"type": "deletion"}]}):
                hub = FakeRules([dict(done, conditions=covering(include), **changes)], default_branch)
                with self.assertRaisesRegex(errors.KitError, "also covers other branches", msg=(include, changes)):
                    setupcmd.protect_plan(hub, "org/app", 42, release_tags=False)
        hub = FakeRules([dict(done, conditions=covering(["~DEFAULT_BRANCH"]), enforcement="disabled")])
        self.assertEqual(setupcmd.protect_plan(hub, "org/app", 42, release_tags=False)[0][0], "protect-main: turn it on")

    def test_a_ruleset_that_comes_back_in_part_changes_nothing(self):
        whole = {"id": 7, "name": "protect-main", "bypass_actors": [], "rules": [{"type": "deletion"}]}
        for part in ({"rules": None}, {"conditions": None}, {"conditions": {"ref_name": {"include": ["refs/heads/main"]}}}, {"enforcement": None}):
            calls = []

            def answer(method, path, data=None):
                calls.append(method)
                if "/contents/" in path:
                    return {"content": base64.b64encode(b"option quick-check github\n").decode(), "encoding": "base64"}
                return FakeRules([dict(whole, **part)])._call(method, path)
            code, printed = run_protect(answer)
            self.assertEqual((code, set(calls)), (1, {"GET"}), part)
            self.assertIn("only a part of the ruleset protect-main", printed)

    def test_a_double_star_is_any_parts_only_as_a_whole_part(self):
        for pattern, covers in (("refs/heads/m**/ain", False), ("refs/heads/**/main", True), ("refs/**/main", True), ("**/main", True),
                                ("**/heads/**/main", True), ("refs/heads/**", True), ("refs/heads/m**", True), ("refs/**", False),
                                ("refs/heads/main/**/*", False), ("refs/heads/x**/main", False)):
            self.assertEqual(setupcmd.ref_matches(pattern, "refs/heads/main", lambda: "trunk"), covers, pattern)
        self.assertTrue(setupcmd.ref_matches("refs/heads/**/fix", "refs/heads/a/b/fix", lambda: "trunk"))

    def test_an_app_that_may_bypass_only_for_prs_is_repaired_and_reported(self):
        narrow = {"id": 7, "name": "protect-main", "rules": setupcmd.MAIN_RULES[:-1],
                  "bypass_actors": [{"actor_id": 42, "actor_type": "Integration", "bypass_mode": "pull_request"}]}
        what, _, _, body = setupcmd.protect_plan(FakeRules([narrow]), "org/app", 42, release_tags=False, on_github=False)[0]
        self.assertEqual(what, "protect-main: let the App bypass it for pushes too, not only for PRs")
        self.assertEqual(body["bypass_actors"], [{"actor_id": 42, "actor_type": "Integration", "bypass_mode": "always"}])
        item = setupcmd.runner_only_item(FakeRules([narrow]), "org/app", [{"type": "update", "ruleset_id": 7}], [], 42)
        self.assertEqual(item.state, "missing")
        self.assertIn("only for PRs", item.detail)

    def test_a_ruleset_on_the_second_page_is_found(self):
        others = [{"id": n, "name": "other-%d" % n, "target": "branch", "source_type": "Repository"} for n in range(100)]
        listed = others + [{"id": 700, "name": "protect-main", "target": "tag", "source_type": "Repository"}]

        def answer(method, path, data=None):
            page = int(re.search(r"[?&]page=(\d+)", path).group(1))
            return listed[(page - 1) * 100:page * 100]
        gh = github.RealGitHub(lambda: ("x", 0.0), "owner")
        with mock.patch.object(gh, "_call", side_effect=answer), self.assertRaisesRegex(errors.KitError, "not the repo's own branch ruleset"):
            setupcmd.protect_plan(gh, "org/app", 42, release_tags=False)

    def test_status_accepts_only_the_gatekeepers_own_app(self):
        content = base64.b64encode(b"option quick-check runner\n").decode()
        app = {"actor_id": 42, "actor_type": "Integration"}
        other = {"actor_id": 43, "actor_type": "Integration"}
        ours, theirs = [{"type": "update", "ruleset_id": 7}], [{"type": "update", "ruleset_id": 8}]
        for bypass, rules, app_id, state, said in (([app], ours, 42, "ok", ""), ([app, other], ours, 42, "missing", "Integration 43 can update"),
                                                   ([other], ours, 0, "unknown", "App 43"), ([], ours, 42, "missing", "not on the bypass list"),
                                                   ([app], theirs, 42, "missing", "protect-main is not what limits")):
            hub = FakeRules([{"id": 7, "name": "protect-main", "bypass_actors": bypass}])
            fake = mock.Mock()
            fake._call.side_effect = lambda method, path: rules if "/rules/branches/" in path else \
                {"content": content, "encoding": "base64"} if "/contents/" in path else hub._call(method, path)
            fake._pages.side_effect = lambda path, fake=fake: fake._call("GET", path)
            with mock.patch.object(setupcmd, "client", return_value=fake):
                item, = setupcmd.github_items(["org/app"], "x", app_id)
            self.assertEqual(item.state, state, (bypass, rules, app_id))
            self.assertIn(said, item.detail)

    def test_a_protected_repo_needs_nothing(self):
        done = {"id": 7, "name": "protect-main", "bypass_actors": [{"actor_id": 42, "actor_type": "Integration"}],
                "rules": setupcmd.MAIN_RULES}
        self.assertEqual(setupcmd.protect_plan(FakeRules([done]), "org/app", 42, release_tags=False), [])


class InstallerTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp()
        self.payload = os.path.join(self.work, "served.pyz")
        with open(self.payload, "wb") as handle:
            handle.write(b"the released kit")
        self.bin = os.path.join(self.work, "bin")
        os.makedirs(self.bin)
        for name, body in (("curl", 'out=""; while [ $# -gt 0 ]; do [ "$1" = -o ] && { out=$2; shift; }; shift; done; cp %s "$out"' % self.payload),
                           ("sudo", 'exec "$@"')):
            path = os.path.join(self.bin, name)
            with open(path, "w") as handle:
                handle.write("#!/bin/sh\n" + body + "\n")
            os.chmod(path, 0o755)

    def run_script(self, checksum, launcher=None):
        text = installer.script("release-9", checksum, "org/dev-kit-2")
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"],
                   KIT_LAUNCHER=launcher or os.path.join(self.work, "lib", "kit.pyz"),
                   KIT_BIN=os.path.join(self.work, "ubin"), KIT_NO_SETUP="1")
        return subprocess.run(["sh", "-c", text], env=env, capture_output=True, text=True)

    def test_it_installs_the_checked_kit_and_a_kit_command(self):
        proc = self.run_script("sha256:" + hashlib.sha256(b"the released kit").hexdigest())
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        with open(os.path.join(self.work, "lib", "kit.pyz"), "rb") as handle:
            self.assertEqual(handle.read(), b"the released kit")
        with open(os.path.join(self.work, "ubin", "kit")) as handle:
            self.assertIn("lib/kit.pyz", handle.read())
        self.assertIn("Next: kit setup", proc.stdout)

    def test_the_kit_command_works_for_a_launcher_path_with_a_space(self):
        launcher = os.path.join(self.work, "my lib", "kit.pyz")
        proc = self.run_script("sha256:" + hashlib.sha256(b"the released kit").hexdigest(), launcher=launcher)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        path = os.path.join(self.bin, "python3")
        with open(path, "w") as handle:
            handle.write('#!/bin/sh\nprintf "%s\\n" "$1"\n')
        os.chmod(path, 0o755)
        ran = subprocess.run([os.path.join(self.work, "ubin", "kit"), "status"], capture_output=True, text=True,
                             env=dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"]))
        self.assertEqual(ran.stdout, launcher + "\n", ran.stderr)

    def test_without_sudo_a_non_root_user_is_told_and_nothing_is_installed(self):
        os.remove(os.path.join(self.bin, "sudo"))
        path = os.path.join(self.bin, "id")
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\necho 501\n")
        os.chmod(path, 0o755)
        env_path = self.bin + os.pathsep + self.only_tools()
        text = installer.script("release-9", "sha256:" + hashlib.sha256(b"the released kit").hexdigest(), "org/dev-kit-2")
        proc = subprocess.run(["sh", "-c", text], capture_output=True, text=True,
                              env=dict(os.environ, PATH=env_path, KIT_LAUNCHER=os.path.join(self.work, "lib", "kit.pyz"),
                                       KIT_BIN=os.path.join(self.work, "ubin"), KIT_NO_SETUP="1"))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("sudo is missing", proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.work, "lib", "kit.pyz")))

    def only_tools(self):
        """A folder with links to the tools install.sh needs, and no sudo."""
        folder = os.path.join(self.work, "tools")
        os.makedirs(folder, exist_ok=True)
        for name in ("python3", "git", "ssh-keygen", "uname", "mktemp", "rm", "cat", "grep", "dirname", "printf", "install",
                     "mv", "cp", "chmod", "shasum", "sha256sum", "awk", "cut", "tr", "sh", "mkdir", "basename"):
            found = shutil.which(name)
            if found and not os.path.exists(os.path.join(folder, name)):
                os.symlink(found, os.path.join(folder, name))
        return folder

    def test_a_download_that_fails_its_checksum_installs_nothing(self):
        proc = self.run_script("sha256:" + "0" * 64)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("does not match its checksum", proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.work, "lib", "kit.pyz")))

    def test_an_existing_launcher_is_left_for_update_launcher(self):
        os.makedirs(os.path.join(self.work, "lib"))
        with open(os.path.join(self.work, "lib", "kit.pyz"), "wb") as handle:
            handle.write(b"old")
        proc = self.run_script("sha256:" + hashlib.sha256(b"the released kit").hexdigest())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("host update-launcher", proc.stdout)
        self.assertIn("older than kit setup", proc.stdout)
        self.assertNotIn("Next: kit setup", proc.stdout)
        with open(os.path.join(self.work, "lib", "kit.pyz"), "rb") as handle:
            self.assertEqual(handle.read(), b"old")

    def test_a_python_older_than_3_8_is_refused(self):
        path = os.path.join(self.bin, "python3")
        with open(path, "w") as handle:
            handle.write('#!/bin/sh\ncase "$*" in *version_info*) exit 1 ;; esac\nexec %s "$@"\n' % sys.executable)
        os.chmod(path, 0o755)
        proc = self.run_script("sha256:" + hashlib.sha256(b"the released kit").hexdigest())
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("older than 3.8", proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.work, "lib", "kit.pyz")))

    def test_values_that_are_not_plain_are_refused(self):
        for version, checksum, repo in (("release-9; rm -rf ~", "sha256:" + "a" * 64, "o/r"), ("release-9", "sha256:xyz", "o/r"),
                                        ("release-9", "sha256:" + "a" * 64, "o/r'; x")):
            with self.assertRaises(errors.KitError):
                installer.script(version, checksum, repo)


class AgentTokenTest(unittest.TestCase):
    def test_the_saved_token_counts_only_when_it_is_private(self):
        home = tempfile.mkdtemp()
        path = os.path.join(home, ".config", "kit", "agent-token")
        with mock.patch.dict(os.environ, {"HOME": home}):
            os.environ.pop(github.AGENT_TOKEN_VAR, None)
            setupcmd.write_private(path, "tok-123\n")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertEqual(github.gh_token_source(allow_gh=False)()[0], "tok-123")
            os.chmod(path, 0o644)
            with self.assertRaises(errors.KitError):
                github.gh_token_source(allow_gh=False)()

    def test_the_fork_is_made_once_and_waited_for(self):
        calls, made = [], []

        class Fake:
            def _call(self, method, path, data=None):
                calls.append((method, path))
                if method == "POST":
                    made.append(path)
                    return {}
                if path == "/repos/bot/app" and made and len([c for c in calls if c == ("GET", "/repos/bot/app")]) > 2:
                    return {"full_name": "bot/app"}
                raise errors.KitError("404")
        self.assertEqual(setupcmd.ensure_fork(Fake(), "org/app", "bot", "app", sleep=lambda s: None), "bot/app")
        self.assertEqual(made, ["/repos/org/app/forks"])

    def test_the_clone_has_origin_upstream_and_a_helper_that_reads_the_token_file(self):
        work = tempfile.mkdtemp()
        upstream = os.path.join(work, "org.git")
        fork = os.path.join(work, "fork.git")
        git(["init", "-q", "--bare", upstream], work)
        git(["init", "-q", "--bare", fork], work)
        folder = setupcmd.ensure_clone(os.path.join(work, "kit-repos", "app"), fork, upstream, "bot", "/home/bot/.config/kit/agent-token")
        self.assertEqual(git(["remote", "get-url", "origin"], folder).strip(), fork)
        self.assertEqual(git(["remote", "get-url", "upstream"], folder).strip(), upstream)
        helper = git(["config", "credential.https://github.com.helper"], folder)
        self.assertIn("username=bot", helper)
        self.assertIn("cat /home/bot/.config/kit/agent-token", helper)
        self.assertNotIn("tok", helper.replace("token", ""))


class HostPlanTest(unittest.TestCase):
    users = {"runner": "kit-runner", "gatekeeper": "kit-gatekeeper", "reviewer": "kit-reviewer"}

    def test_with_agent_adds_the_agent_user(self):
        steps = hostsetup.plan("linux", "kit.pyz", self.users, ["org/app"], host_name="t", agent_user="kit-agent")
        self.assertTrue(any("make the kit-agent OS user" in s.what for s in steps))
        self.assertFalse(any("kit-agent" in s.what for s in hostsetup.plan("linux", "kit.pyz", self.users, [], host_name="t")))

    def starting_kit_step(self, install_dir, pyz_path):
        with mock.patch.object(hostsetup, "INSTALL_DIR", install_dir):
            steps = hostsetup.plan("linux", pyz_path, self.users, [], host_name="t")
        return [s for s in steps if s.what.startswith("install the host's starting kit")][0]

    def test_the_starting_kit_step_works_when_install_sh_already_put_the_kit_there(self):
        install_dir = os.path.join(tempfile.mkdtemp(), "lib", "kit")
        os.makedirs(install_dir)
        launcher = os.path.join(install_dir, "kit.pyz")
        with open(launcher, "w") as handle:
            handle.write("the kit")
        for command in self.starting_kit_step(install_dir, launcher).commands:
            subprocess.run(command, check=True, capture_output=True)
        with open(launcher) as handle:
            self.assertEqual(handle.read(), "the kit")

    def test_the_starting_kit_step_copies_a_kit_from_elsewhere(self):
        work = tempfile.mkdtemp()
        source = os.path.join(work, "kit.pyz")
        with open(source, "w") as handle:
            handle.write("the kit")
        install_dir = os.path.join(work, "lib", "kit")
        for command in self.starting_kit_step(install_dir, source).commands:
            subprocess.run(command, check=True, capture_output=True)
        with open(os.path.join(install_dir, "kit.pyz")) as handle:
            self.assertEqual(handle.read(), "the kit")

    def test_wsl_writes_the_windows_script_and_says_how_to_run_it(self):
        with mock.patch.dict(os.environ, {"KIT_FAKE_WSL": "1", "WSL_DISTRO_NAME": "Ubuntu-20.04; calc"}):
            steps = hostsetup.plan("linux", "kit.pyz", self.users, [], host_name="t")
            hints = hostsetup.Linux(self.users).owner_hints()
        script = [s.files[hostsetup.WINDOWS_SCRIPT] for s in steps if hostsetup.WINDOWS_SCRIPT in s.files][0]
        self.assertIn("vmIdleTimeout=-1", script)
        self.assertIn("-d Ubuntu-20.04calc --exec /bin/true", script)
        self.assertIn("New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME", script)
        self.assertIn("powercfg /change standby-timeout-ac 0", script)
        self.assertIn("powershell.exe -ExecutionPolicy Bypass -File", hints[0])


class AddKeyTest(unittest.TestCase):
    def test_it_waits_for_a_new_download_of_this_apps_key(self):
        folder = tempfile.mkdtemp()
        old = os.path.join(folder, "kit-gatekeeper.2020-01-01.private-key.pem")
        with open(old, "w") as handle:
            handle.write("old")
        os.utime(old, (1, 1))
        other = os.path.join(folder, "other-app.2026.private-key.pem")
        with open(other, "w") as handle:
            handle.write("x")
        ticks = []

        def sleep(_):
            ticks.append(1)
            if len(ticks) == 2:
                with open(os.path.join(folder, "kit-gatekeeper.2026-12-20.private-key.pem"), "w") as handle:
                    handle.write("new")
        found = setupcmd.wait_for_pem(folder, since=os.path.getmtime(other), slug="kit-gatekeeper", timeout=10, sleep=sleep)
        self.assertTrue(found.endswith("kit-gatekeeper.2026-12-20.private-key.pem"))
        with self.assertRaises(errors.KitError):
            setupcmd.wait_for_pem(tempfile.mkdtemp(), since=0, slug="kit-gatekeeper", timeout=2, sleep=lambda s: None)


class AccountsTest(unittest.TestCase):
    def test_a_missing_org_or_agent_account_gives_the_steps_to_make_it(self):
        def get(path):
            if path in ("/orgs/new-org", "/users/ghost-bot"):
                raise setupcmd.GitHubGetError("GitHub GET %s failed: 404" % path, 404)
            return {}
        problems = setupcmd.account_problems("new-org", "ghost-bot", get)
        self.assertEqual(len(problems), 2)
        self.assertIn("account/organizations/new?plan=free", problems[0])
        self.assertIn("name it new-org", problems[0])
        self.assertIn("ghost-bot", problems[1])
        self.assertIn("/signup", problems[1])
        self.assertIn("/signup", setupcmd.account_problems("org", "<agent>", get)[0])
        self.assertEqual(setupcmd.account_problems("org", "bot", get), [])

    def test_no_answer_from_github_is_not_a_missing_account(self):
        def down(path):
            raise setupcmd.GitHubGetError("GitHub GET %s failed: timed out" % path)
        self.assertEqual(setupcmd.account_problems("org", "bot", down), [])
        self.assertEqual(setupcmd.account_problems("org404", "bot404", down), [])


class StatusTest(SandboxTest):
    def test_status_lists_the_gaps_with_the_next_command_and_the_project_rows(self):
        sb = self.sb
        proc = sb.kit_run(["setup", "status", "--offline"], sb.agent, "agent", check=False)
        out = proc.stdout
        self.assertIn("Project:", out, proc.stderr)
        self.assertIn("ok   owner role", out)
        self.assertIn("Runner host:", out)
        self.assertIn("steps to go", out)
        self.assertNotIn("Traceback", proc.stderr)

    def test_render_marks_each_state_and_says_when_all_is_done(self):
        text = setupcmd.render([setupcmd.Item("Runner host", "launcher up to date", "missing", "every repo pins release-9",
                                              "sudo kit host update-launcher")])
        self.assertIn("TODO launcher up to date (every repo pins release-9)", text)
        self.assertIn("next: sudo kit host update-launcher", text)
        self.assertIn("Everything is set up.", setupcmd.render([setupcmd.Item("A", "x", "ok")]))


class AdminReadsTheGatekeepersCloneTest(SandboxTest):
    def setUp(self):
        super().setUp()
        self.calls = os.path.join(self.sb.dir, "sudo-calls")
        fake_bin = harness.other_owner_bin(self.sb.dir, self.calls)
        self.installed = os.path.join(self.sb.dir, "launcher", "kit.pyz")
        os.makedirs(os.path.dirname(self.installed))
        shutil.copy(pyz("release-2"), self.installed)
        pin(self.sb, "release-1", source="https://github.com/org/kit/releases/download")
        self.sb.poll()
        patcher = mock.patch.dict(os.environ, {"KIT_HOST_CONFIG": self.sb.hosts["wsl-a"], "KIT_TEST_OTHER_OWNER": "1",
                                               "PATH": fake_bin + os.pathsep + os.environ["PATH"]})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.host = hostmod.load()

    def test_a_non_admin_is_refused_and_an_admin_reads_as_the_gatekeeper(self):
        with mock.patch.dict(os.environ, harness.fake_os_users(self.sb.dir, admin=False)):
            update = launcher.update_source(self.host, self.installed)
            self.assertIsNone(update.source)
            self.assertIn("another user owns", update.why)
            self.assertIn("cannot be read here", launcher.status_line(self.host, self.installed))
            self.assertIsNone(setupcmd.state_lock(self.host, self.host.repos()[0]))
        self.assertFalse(os.path.exists(self.calls))
        with mock.patch.dict(os.environ, harness.fake_os_users(self.sb.dir, admin=True)):
            update = launcher.update_source(self.host, self.installed)
            self.assertEqual(update.why, "")
            self.assertEqual(update.source[0].get("version"), "release-1")
            self.assertEqual(setupcmd.state_lock(self.host, self.host.repos()[0])["version"], "release-1")
            self.assertTrue(setupcmd.host_key_listed())
        with open(self.calls) as handle:
            calls = handle.read().splitlines()
        self.assertTrue(calls and all(line.startswith("sudo -n -u %s -H -- git " % self.host.users()["gatekeeper"]) for line in calls), calls)
        self.assertEqual(gitutil.run_as(), [])

    def test_update_launcher_says_it_needs_sudo_before_reading_anything(self):
        proc = self.sb.kit_run(["host", "update-launcher", "--path", self.installed], self.sb.dir, "kit-gatekeeper[bot]", "wsl-a",
                               check=False, KIT_TEST_OTHER_OWNER="1", **harness.fake_os_users(self.sb.dir, admin=False))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("needs an admin", proc.stdout + proc.stderr)
        self.assertNotIn("another user owns", proc.stdout + proc.stderr)


class SetupAccountsWhenSettingsAreUnreadableTest(unittest.TestCase):
    def test_a_private_repos_settings_read_without_a_token_does_not_ask_for_the_agent_account(self):
        def github(path):
            if path.startswith("/repos/"):
                raise errors.KitError("GitHub GET %s failed: 404" % path)
            return {}
        with mock.patch.object(setupcmd, "here", return_value=(None, None)), \
                mock.patch.object(setupcmd, "anonymous_get", side_effect=github):
            self.assertIsNone(setupcmd.agent_login_for("org/private-app"))
            setupcmd.wait_for_accounts("org/private-app", True)

    def test_readable_settings_with_no_agent_login_still_ask_for_the_account(self):
        self.assertIn("/signup", setupcmd.account_problems("org", "", lambda path: {})[0])
        self.assertEqual(setupcmd.account_problems("org", None, lambda path: {}), [])


class HostStepsAreSkippedWhenDoneTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        config = os.path.join(self.folder, "host")
        with open(config, "w") as handle:
            handle.write("repo  org/app\n")
        patcher = mock.patch.dict(os.environ, dict(harness.fake_os_users(self.folder), KIT_HOST_CONFIG=config))
        patcher.start()
        self.addCleanup(patcher.stop)

    def needed(self, repos, items, with_agent=False):
        with mock.patch.object(setupcmd, "host_items", return_value=items):
            return setupcmd.host_setup_needed(repos, with_agent)

    def test_host_setup_runs_only_for_work_it_has_left(self):
        done = [setupcmd.Item("Runner host", "launcher", "ok")]
        self.assertFalse(self.needed(["org/app"], done))
        self.assertTrue(self.needed(["org/other"], done))
        self.assertTrue(self.needed(["org/app"], done, with_agent=True))
        self.assertTrue(self.needed([], [setupcmd.Item("Runner host", "scheduled jobs", "missing", "", "any words", setupcmd.HOST_SETUP)]))
        self.assertFalse(self.needed([], [setupcmd.Item("Runner host", "Gatekeeper App key", "missing", "", "sudo kit host setup")]))


class WatchInstallNotesTest(unittest.TestCase):
    def test_the_real_install_prints_the_notes_too(self):
        from kit import commands
        plan = {"files": {}, "install": [], "hints": ["The Mac runs it only while it is awake"]}
        args = mock.Mock(dry_run=False)
        with mock.patch.object(commands, "watch_plan", return_value=plan), \
                mock.patch.object(watch, "system_name", return_value="macos"), \
                mock.patch.object(watch, "apply", return_value=["loaded"]), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(commands.cmd_watch_install(args), 0)
        self.assertIn("note: The Mac runs it only while it is awake", out.getvalue())


class ShellSafeValuesTest(unittest.TestCase):
    def test_the_credential_helper_reads_a_token_file_under_a_home_with_spaces(self):
        token_file = os.path.join(tempfile.mkdtemp(), "Jo Smith", "agent-token")
        setupcmd.write_private(token_file, "tok-123\n")
        helper = setupcmd.credential_helper("bot", token_file)
        proc = subprocess.run(["sh", "-c", helper[1:] + " get"], capture_output=True, text=True)
        self.assertEqual(proc.stdout.split(), ["username=bot", "password=tok-123"], proc.stderr)

    def test_add_host_stays_off_an_unrelated_feature_branch(self):
        work = tempfile.mkdtemp()
        git(["init", "-q", "-b", "feat/x"], work)
        with open(os.path.join(work, "kit.lock"), "w") as handle:
            handle.write("version=release-8\n")
        git(["add", "kit.lock"], work)
        git(["-c", "user.name=t", "-c", "user.email=t@x", "commit", "-qm", "x"], work)
        env = dict(os.environ, PYTHONPATH=os.path.join(harness.ROOT, "src"))
        proc = subprocess.run([sys.executable, "-m", "kit", "lock", "add-host", "tp", "ssh-ed25519 AAAAC3Nz"], cwd=work, env=env,
                              capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("its own PR", proc.stderr + proc.stdout)
        with open(os.path.join(work, "kit.lock")) as handle:
            self.assertEqual(handle.read(), "version=release-8\n")


def run_guided_setup(steps, answers=(), codes=(), left_to_commit="", **flags):
    args = mock.Mock(role="project", repo=["org/app"], dry_run=False, yes=False)
    for key, value in flags.items():
        setattr(args, key, value)
    ran, asked, answers, codes = [], [], list(answers), list(codes)

    def run(argv):
        ran.append(argv)
        return mock.Mock(returncode=codes.pop(0) if codes else 0)
    with mock.patch.object(setupcmd, "project_steps", return_value=steps), \
            mock.patch.object(setupcmd, "wait_for_accounts") as wait, \
            mock.patch.object(setupcmd, "uncommitted_settings", return_value=left_to_commit), \
            mock.patch.object(setupcmd, "yes_no", side_effect=lambda q, d, a=None: asked.append(q) or (answers.pop(0) if answers else True)), \
            mock.patch.object(setupcmd.subprocess, "run", side_effect=run), \
            mock.patch("sys.stdout", new_callable=io.StringIO) as out:
        code = setupcmd.cmd_setup(args)
    return code, ran, asked, wait, out.getvalue()


class GuidedSetupTest(unittest.TestCase):
    def steps(self):
        return [setupcmd.Step("done one", lambda: False, ["done"], "already there"),
                setupcmd.Step("first", lambda: True, ["first"], "a"),
                setupcmd.Step("second", lambda: True, ["second"], "b"),
                setupcmd.Step("third", lambda: True, ["third"], "c")]

    def test_done_steps_are_skipped_a_no_skips_one_and_the_rest_run(self):
        code, ran, asked, wait, out = run_guided_setup(self.steps(), answers=[True, False, True])
        self.assertEqual(code, 0)
        self.assertEqual(ran, [["first"], ["third"]])
        self.assertEqual(len(asked), 3)
        self.assertIn("already done", out)
        wait.assert_called_once_with("org/app", None)

    def test_a_step_whose_state_cannot_be_read_says_why_and_is_offered(self):
        def unreadable():
            raise errors.KitError("the clone is not readable")
        code, ran, asked, _, out = run_guided_setup([setupcmd.Step("odd", unreadable, ["odd"], "x")])
        self.assertEqual((code, ran, len(asked)), (0, [["odd"]], 1))
        self.assertIn("cannot tell whether it is done (the clone is not readable)", out)

    def test_an_agent_without_a_repo_is_told_the_other_roles(self):
        args = mock.Mock(role="agent", repo=[], dry_run=True, yes=False)
        with self.assertRaises(errors.KitError) as caught:
            setupcmd.agent_steps(args)
        self.assertIn("sudo kit setup --role host", str(caught.exception))
        self.assertIn("inside its clone", str(caught.exception))

    def test_a_project_left_with_uncommitted_kit_settings_is_told_to_commit_it(self):
        _, _, _, _, out = run_guided_setup([setupcmd.Step("tour", lambda: True, ["tour"], "x")], left_to_commit="on branch main")
        self.assertIn("kit-settings has changes that are not committed yet (on branch main)", out)
        _, _, _, _, out = run_guided_setup([setupcmd.Step("tour", lambda: True, ["tour"], "x")])
        self.assertNotIn("not committed", out)

    def test_uncommitted_settings_names_the_branch(self):
        work = tempfile.mkdtemp()
        git(["init", "-q", "-b", "main"], work)
        with open(os.path.join(work, "kit-settings"), "w") as handle:
            handle.write("role owner github=o\n")
        git(["add", "kit-settings"], work)
        git(["commit", "-qm", "x"], work)
        cwd = os.getcwd()
        os.chdir(work)
        try:
            self.assertEqual(setupcmd.uncommitted_settings(), "")
            with open("kit-settings", "a") as handle:
                handle.write("option x=1\n")
            self.assertEqual(setupcmd.uncommitted_settings(), "on branch main")
        finally:
            os.chdir(cwd)

    def test_a_step_whose_probe_fails_with_an_os_error_is_offered_with_the_reason(self):
        def probe():
            raise PermissionError("cannot read /etc/kit")
        code, ran, _, _, out = run_guided_setup([setupcmd.Step("probe", probe, ["probe"], "x")])
        self.assertEqual((code, ran), (0, [["probe"]]))
        self.assertIn("cannot tell whether it is done (cannot read /etc/kit)", out)

    def test_a_failed_step_stops_with_its_exit_code(self):
        code, ran, _, _, out = run_guided_setup(self.steps(), codes=[0, 7])
        self.assertEqual(code, 7)
        self.assertEqual(ran, [["first"], ["second"]])
        self.assertIn("that step failed (exit 7)", out)

    def test_dry_run_lists_the_commands_without_waiting_for_accounts_or_running(self):
        code, ran, asked, wait, out = run_guided_setup(self.steps(), dry_run=True)
        self.assertEqual((code, ran, asked), (0, [], []))
        wait.assert_not_called()
        self.assertIn("$ first", out)

    def test_a_host_set_up_by_a_non_admin_runs_again_under_sudo(self):
        args = mock.Mock(role="host", repo=["org/app"], dry_run=False, yes=False)
        with mock.patch.dict(os.environ, harness.fake_os_users(tempfile.mkdtemp(), admin=False)), \
                mock.patch.object(setupcmd.os, "execvp", side_effect=SystemExit(0)) as execvp, \
                mock.patch.object(sys, "argv", ["kit.pyz", "setup", "--role", "host", "--repo", "org/app"]), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            with self.assertRaises(SystemExit):
                setupcmd.cmd_setup(args)
        argv = execvp.call_args[0][1]
        self.assertEqual(argv[0], "sudo")
        self.assertEqual(argv[-5:], ["setup", "--role", "host", "--repo", "org/app"])

    def test_the_role_guess_follows_admin_and_clone(self):
        with mock.patch.dict(os.environ, harness.fake_os_users(tempfile.mkdtemp(), admin=True)):
            self.assertEqual(setupcmd.guess_role(), "host")
        with mock.patch.dict(os.environ, harness.fake_os_users(tempfile.mkdtemp(), admin=False)):
            with mock.patch.object(setupcmd, "here", return_value=("/repo", object())):
                self.assertEqual(setupcmd.guess_role(), "project")
            with mock.patch.object(setupcmd, "here", return_value=(None, None)):
                self.assertEqual(setupcmd.guess_role(), "agent")


class FindInstallationTest(unittest.TestCase):
    def test_a_key_that_cannot_sign_fails_at_once(self):
        slept = []
        with mock.patch.object(github, "app_jwt", side_effect=errors.KitError("could not sign")):
            with self.assertRaises(errors.KitError):
                appcmd.find_installation("1", "/no/key.pem", "https://api.invalid", "org", timeout=900, sleep=slept.append)
        self.assertEqual(slept, [])


    def test_a_refused_key_stops_at_once_and_says_why(self):
        import urllib.error
        for code in (401, 403):
            slept = []
            refused = urllib.error.HTTPError("https://api.invalid/app/installations", code, "refused", {}, None)
            with mock.patch.object(github, "app_jwt", return_value="jwt"), \
                    mock.patch.object(appcmd.urllib.request, "urlopen", side_effect=refused):
                with self.assertRaises(errors.KitError) as caught:
                    appcmd.find_installation("1", "k", "https://api.invalid", "org", timeout=900, sleep=slept.append)
            self.assertIn("HTTP %d" % code, str(caught.exception))
            self.assertIn("clock", str(caught.exception))
            self.assertEqual(slept, [])


class HostStepsNeedARepoTest(unittest.TestCase):
    def steps(self, repo, served):
        rows = [types.SimpleNamespace(name=name) for name in served]
        host = mock.Mock(repos=lambda: rows, github=lambda: {}, users=lambda: {"gatekeeper": "kit-gatekeeper"})
        args = types.SimpleNamespace(repo=repo, with_agent=False, name=None)
        with mock.patch.dict(os.environ, harness.fake_os_users(tempfile.mkdtemp(), admin=True)), \
                mock.patch.object(setupcmd.hostmod, "load", return_value=host):
            return setupcmd.host_steps(args)

    def test_no_repo_and_no_served_repo_refuses_instead_of_a_placeholder_org(self):
        with self.assertRaises(errors.KitError) as caught:
            self.steps([], [])
        self.assertIn("--role host --repo <org>/<repo>", str(caught.exception))

    def test_the_app_steps_use_the_org_of_the_repo_or_the_served_repo(self):
        for repo, served in ((["my-org/app"], []), ([], ["my-org/app"])):
            app_steps = [s for s in self.steps(repo, served) if s.name.startswith("Gatekeeper App")]
            self.assertEqual([s.argv[-2:] for s in app_steps], [["--org", "my-org"], ["--org", "my-org"]])


class AppAddKeyWithoutHostConfigTest(unittest.TestCase):
    def test_it_prints_the_set_app_line_instead_of_a_traceback(self):
        work = tempfile.mkdtemp()
        pem = os.path.join(work, "kit-gatekeeper.private-key.pem")
        with open(pem, "w") as handle:
            handle.write("not a real key, only the PRIVATE KEY----- marker the command looks for\n")
        args = types.SimpleNamespace(org="org", app_slug=None, key_path=os.path.join(work, "app.pem"), force=False,
                                     downloads=work, timeout=1, app_id="7")
        host = mock.Mock(repos=lambda: [], github=lambda: {})
        with mock.patch.object(setupcmd.hostmod, "load", return_value=host), \
                mock.patch.object(setupcmd.hostmod, "config_path", return_value=os.path.join(work, "no-host-config")), \
                mock.patch.object(setupcmd.appcmd, "gatekeeper_entry", return_value=None), \
                mock.patch.object(setupcmd, "wait_for_pem", return_value=pem), \
                mock.patch.object(setupcmd.appcmd, "find_installation", return_value=99), \
                mock.patch.object(setupcmd.appcmd, "write_github_row") as write_row, \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(setupcmd.cmd_app_add_key(args), 0)
        write_row.assert_not_called()
        self.assertIn("No host config here yet", out.getvalue())
        self.assertIn("--app-id 7 --installation-id 99", out.getvalue())
        self.assertTrue(os.path.isfile(os.path.join(work, "app.pem")))


class AgentAndProjectStepsTest(unittest.TestCase):
    def test_agent_steps_need_a_repo_and_skip_what_is_done(self):
        with self.assertRaises(errors.KitError):
            setupcmd.agent_steps(mock.Mock(repo=[]))
        home = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"HOME": home}), mock.patch.object(setupcmd, "agent_token", return_value="tok"):
            steps = setupcmd.agent_steps(mock.Mock(repo=["org/app"]))
            self.assertEqual([s.needed() for s in steps], [True, True])
            self.assertIn("watch install --agent codex", steps[1].argv[-1])
            os.makedirs(os.path.join(home, "kit-repos", "app", ".git"))
            os.makedirs(os.path.join(home, "Library", "LaunchAgents"))
            open(os.path.join(home, "Library", "LaunchAgents", "dev.kit.watch.plist"), "w").close()
            self.assertEqual([s.needed() for s in steps], [False, False])

    def test_yes_on_a_fresh_project_tours_inside_kit_install(self):
        with mock.patch.object(setupcmd, "here", return_value=(None, None)):
            steps = setupcmd.project_steps(mock.Mock(yes=True))
        self.assertIn("--yes", steps[0].argv)
        self.assertNotIn("--no-tour", steps[0].argv)
        self.assertIn("does not apply", steps[1].needed())

    def test_install_yes_puts_the_tours_rows_in_the_install_commit(self):
        work = tempfile.mkdtemp()
        git(["init", "-q", "-b", "main"], work)
        with open(os.path.join(work, "app.py"), "w") as handle:
            handle.write("print('hi')\n")
        git(["add", "app.py"], work)
        git(["-c", "user.name=t", "-c", "user.email=t@x", "commit", "-qm", "app"], work)
        env = dict(harness.outer_env(), GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@x")
        proc = subprocess.run([sys.executable, pyz("release-1"), "install", "--yes", "--owner", "boss", "--agent", "bot"], cwd=work,
                              env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("option   review-rounds  3", git(["show", "HEAD:kit-settings"], work))
        self.assertEqual(git(["status", "--porcelain", "--", "kit-settings"], work).strip(), "")

    def test_the_launcher_step_skips_with_a_reason_while_pins_are_unknown_or_too_old(self):
        def kit(with_setup):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("kit/__main__.py", "")
                if with_setup:
                    archive.writestr("kit/setupcmd.py", "")
            return buffer.getvalue()
        cases = [(launcher.LauncherUpdate(None, "what org/app pins is not known yet"), "not known yet"),
                 (launcher.LauncherUpdate(None, "already", True), False),
                 (launcher.LauncherUpdate(({"version": "release-8"}, kit(False)), ""), "has no `kit setup`"),
                 (launcher.LauncherUpdate(({"version": "release-9"}, kit(True)), ""), True)]
        for update, expected in cases:
            with mock.patch.object(setupcmd.hostmod, "load"), mock.patch.object(launcher, "update_source", return_value=update):
                got = setupcmd.launcher_step_needed()
            if isinstance(expected, str):
                self.assertIn(expected, got)
            else:
                self.assertIs(got, expected)

    def test_a_skip_reason_is_printed_and_the_next_steps_still_run(self):
        steps = [setupcmd.Step("launcher", lambda: "pins not known yet", ["launcher"], "x"),
                 setupcmd.Step("check", lambda: True, ["check"], "y")]
        code, ran, _, _, out = run_guided_setup(steps)
        self.assertEqual((code, ran), (0, [["check"]]))
        self.assertIn("skipped for now: pins not known yet", out)


class HostStepReasonsTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        patcher = mock.patch.dict(os.environ, harness.fake_os_users(self.home, {setupcmd.AGENT_USER: os.path.join(self.home, "agent")}))
        patcher.start()
        self.addCleanup(patcher.stop)
        row = types.SimpleNamespace(name="org/app")
        self.host = mock.Mock(repos=lambda: [row], github=lambda: {})
        loader = mock.patch.object(setupcmd.hostmod, "load", return_value=self.host)
        loader.start()
        self.addCleanup(loader.stop)

    def test_without_the_agents_clone_the_host_key_step_skips_with_how_to_go_on(self):
        with mock.patch.object(setupcmd, "host_key_listed", return_value=False):
            reason = setupcmd.host_key_step_needed()
            self.assertIn("kit setup --role agent", reason)
            os.makedirs(os.path.join(self.home, "agent", "kit-repos", "app", ".git"))
            self.assertIs(setupcmd.host_key_step_needed(), True)
        with mock.patch.object(setupcmd, "host_key_listed", return_value=True):
            self.assertIs(setupcmd.host_key_step_needed(), False)

    def args(self, **flags):
        values = dict(first_host=False, another_host=False, yes=True, dry_run=False, asked_kind=None)
        values.update(flags)
        return types.SimpleNamespace(**values)

    def test_the_app_steps_say_which_applies(self):
        first, another = self.args(first_host=True), self.args(another_host=True)
        self.assertIs(setupcmd.app_step_needed(first, "first"), True)
        self.assertIn("step before", setupcmd.app_step_needed(first, "another"))
        self.assertIs(setupcmd.app_step_needed(another, "another"), True)
        self.assertIn("only on the org's first Runner host", setupcmd.app_step_needed(another, "first"))
        unknown = self.args()
        self.assertIn("--first-host", setupcmd.app_step_needed(unknown, "first"))
        self.assertIn("--another-host", setupcmd.app_step_needed(unknown, "another"))
        self.host.github = lambda: {"app-id": "1"}
        self.assertIs(setupcmd.app_step_needed(unknown, "first"), False)

    def test_on_a_terminal_it_asks_once_which_host_this_is(self):
        args = self.args(yes=False)
        with mock.patch.object(setupcmd.sys.stdin, "isatty", return_value=True), \
                mock.patch.object(setupcmd, "yes_no", return_value=False) as asked:
            self.assertIn("only on the org's first", setupcmd.app_step_needed(args, "first"))
            self.assertIs(setupcmd.app_step_needed(args, "another"), True)
        self.assertEqual(asked.call_count, 1)


class FindInstallationClockTest(unittest.TestCase):
    def test_the_timeout_counts_real_time_not_sleeps(self):
        now = [0.0]

        def sleep(seconds):
            now[0] += 30
        with mock.patch.object(github, "app_jwt", return_value="jwt"), \
                mock.patch.object(appcmd.urllib.request, "urlopen", side_effect=OSError("down")):
            self.assertIsNone(appcmd.find_installation("1", "k", "https://api.invalid", "org", timeout=60, sleep=sleep,
                                                       clock=lambda: now[0]))
        self.assertEqual(now[0], 60)


class HostKeyPrScriptTest(unittest.TestCase):
    def run_script(self, kit_exit):
        work = tempfile.mkdtemp()
        upstream = os.path.join(work, "org-app")
        os.makedirs(upstream)
        git(["init", "-q", "-b", "main"], upstream)
        git(["commit", "-q", "--allow-empty", "-m", "start"], upstream)
        clone = os.path.join(work, "app")
        git(["clone", "-q", "-o", "upstream", upstream, clone], work)
        leftover = clone + "-pr-host-key-tp"
        os.makedirs(leftover)
        with open(os.path.join(leftover, "stale"), "w") as handle:
            handle.write("from an earlier run")
        bin_dir, log = os.path.join(work, "bin"), os.path.join(work, "kit.log")
        os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, "kit"), "w") as handle:
            handle.write('#!/bin/sh\necho "$(basename "$PWD") $*" >> %s\nexit %d\n' % (log, kit_exit))
        os.chmod(os.path.join(bin_dir, "kit"), 0o755)
        script = setupcmd.host_key_pr_script(clone, "tp", "ssh-ed25519 AAAA tp", "main")
        proc = subprocess.run(["bash", "-c", script], env=dict(os.environ, PATH=bin_dir + os.pathsep + os.environ["PATH"]),
                              capture_output=True, text=True)
        with open(log) as handle:
            return proc, handle.read().splitlines(), leftover, clone

    def test_a_leftover_folder_is_replaced_and_the_worktree_removed_after_the_pr(self):
        proc, calls, worktree, clone = self.run_script(0)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(calls, ["app-pr-host-key-tp lock add-host tp ssh-ed25519 AAAA tp",
                                 "app-pr-host-key-tp pr --summary Add the tp Runner host's signing key"])
        self.assertFalse(os.path.exists(worktree))
        self.assertIn("kit/host-key-tp", git(["branch", "--list", "kit/host-key-tp"], clone))

    def test_a_failed_step_keeps_its_exit_code_and_still_removes_the_worktree(self):
        proc, calls, worktree, _ = self.run_script(5)
        self.assertEqual(proc.returncode, 5)
        self.assertEqual(len(calls), 1)
        self.assertFalse(os.path.exists(worktree))


class GitUserPerThreadTest(unittest.TestCase):
    def test_another_thread_does_not_see_this_threads_user(self):
        import threading
        seen = []
        with gitutil.as_user("kit-gatekeeper"):
            self.assertEqual(gitutil.git_argv(["status"])[:4], ["sudo", "-n", "-u", "kit-gatekeeper"])
            worker = threading.Thread(target=lambda: seen.append(gitutil.git_argv(["status"])))
            worker.start()
            worker.join()
        self.assertEqual(seen, [["git", "status"]])
        self.assertEqual(gitutil.git_argv(["status"]), ["git", "status"])

    def test_an_environment_is_never_put_on_the_sudo_line(self):
        with gitutil.as_user("kit-gatekeeper"):
            with self.assertRaises(errors.KitError):
                gitutil.git_argv(["push"], {"GIT_CONFIG_VALUE_0": "AUTHORIZATION: basic secret"})
        self.assertEqual(gitutil.git_argv(["push"], {"GIT_X": "1"}), ["git", "push"])

    def test_the_scans_and_the_rules_run_git_as_that_user_too(self):
        ran = []

        def record(argv, **kwargs):
            ran.append(argv)
            if "rev-parse" in argv or "write-tree" in argv:
                return subprocess.CompletedProcess(argv, 0, b"a" * 40 + b"\n", b"")
            return subprocess.CompletedProcess(argv, 0, b"" if not kwargs.get("text") else "", b"" if not kwargs.get("text") else "")
        def stream(argv, **kwargs):
            ran.append(argv)
            process = mock.MagicMock()
            process.__enter__.return_value = process
            process.stdout = io.BytesIO()
            process.wait.return_value = 0
            return process

        with mock.patch.object(gitutil.subprocess, "run", record), mock.patch.object(gitutil.subprocess, "Popen", stream), \
                gitutil.as_user("kit-gatekeeper"):
            secretguard.tree_findings("/repo", {})
            secretguard.scan_range("/repo", "main")
            secretguard.scan_staged("/repo", {})
            secretguard.scan_push("/repo", {})
            rules.grep("/repo", "word", regex=False)
        self.assertEqual({tuple(argv[:6]) for argv in ran}, {("sudo", "-n", "-u", "kit-gatekeeper", "-H", "--")})
        commands = [argv[argv.index("git") + 1:] for argv in ran]
        scans = [argv for argv in ran if "--no-replace-objects" in argv]
        self.assertEqual([args[0] for args in commands if args[0] != "--no-replace-objects"],
                         ["ls-files", "rev-parse", "rev-parse", "grep"])
        self.assertCountEqual([args[1] for args in commands if args[0] == "--no-replace-objects"],
                              ["rev-parse"] * 2 + ["write-tree"] + ["diff"] * 4 + ["log"] * 2)
        for argv in scans:
            self.assertEqual(argv[6:9], ["/usr/bin/env", "GIT_GRAFT_FILE=" + os.devnull, "git"])

    def test_a_diff_that_is_not_utf8_is_read_and_bytes_stay_bytes(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            with open(os.path.join(repo, "word"), "wb") as handle:
                handle.write(b"na\xefve AKIA" + b"A" * 16 + b"\n")
            blob = gitutil.out(["hash-object", "-w", "word"], cwd=repo)
            git(["update-index", "--add", "--cacheinfo", "100644,%s,%s" % (blob, os.fsdecode(b"caf\xe9"))], repo)
            self.assertIn("na\ufffdve", secretguard.read_diff(repo, ["diff", "--cached"]))
            self.assertEqual([what for what, _ in secretguard.scan_staged(repo, {})], ["an AWS access key"])
            self.assertIn(b"caf\xe9", gitutil.run_bytes(["ls-files", "-z"], cwd=repo).stdout)
            self.assertEqual(gitutil.run_bytes(["no-such-command"], cwd=repo).returncode, 1)

    def test_the_overview_merge_reads_its_own_scratch_files_inside_as_user(self):
        with gitutil.as_user("no-such-user"):
            self.assertEqual(overview._merge_text("one\n2\nthree\n", "1\n2\n3\n", "1\n2\n3\nfour\n")[1], False)
            self.assertEqual(overview._merge_text("one\n2\n3\n4\n5\n", "1\n2\n3\n4\n5\n", "1\n2\n3\n4\nfive\n"),
                             ("one\n2\n3\n4\nfive\n", True))
            self.assertEqual(gitutil.git_argv(["status"])[:4], ["sudo", "-n", "-u", "no-such-user"])

    def test_a_scan_whose_git_fails_stops_and_never_counts_as_clean(self):
        with tempfile.TemporaryDirectory() as folder:
            for scan in (lambda: secretguard.tree_findings(folder, {}), lambda: secretguard.scan_range(folder, "main"),
                         lambda: secretguard.scan_staged(folder, {}), lambda: secretguard.scan_push(folder, {}),
                         lambda: checks.run_builtin("secrets", checks.Context(folder, None, None))):
                with self.assertRaises(errors.KitError):
                    scan()

    def test_a_sudo_that_does_not_run_git_is_never_read_as_no_match(self):
        with tempfile.TemporaryDirectory() as folder:
            git(["init", "-q"], folder)
            sudo = os.path.join(folder, "sudo")
            with open(sudo, "w") as handle:
                handle.write('#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done; shift\n'
                             '[ "$2" != "$DENIED" ] || { echo "sudo: a password is required" >&2; exit 1; }\nexec "$@"\n')
            os.chmod(sudo, 0o755)
            path = folder + os.pathsep + os.environ["PATH"]
            with gitutil.as_user("kit-gatekeeper"):
                with mock.patch.dict(os.environ, {"PATH": path, "DENIED": "none"}):
                    self.assertEqual(rules.grep(folder, "no-such" + "-word", regex=False), [])
                    self.assertIsNone(gitutil.rev("no-such-ref", cwd=folder))
                for denied, call in (("grep", lambda: rules.grep(folder, "no-such" + "-word", regex=False)),
                                     ("rev-parse", lambda: gitutil.rev("no-such-ref", cwd=folder))):
                    with mock.patch.dict(os.environ, {"PATH": path, "DENIED": denied}):
                        self.assertEqual(gitutil.run(["--version"]).returncode, 0)
                        with self.assertRaisesRegex(errors.KitError, "git %s as kit-gatekeeper failed: sudo" % denied):
                            call()

    def test_a_push_that_only_deletes_a_branch_scans_nothing(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            self.assertEqual(secretguard.scan_push(repo, {}, "(delete) %s refs/heads/x %s\n" % ("0" * 40, "a" * 40)), [])
            with self.assertRaises(errors.KitError):
                secretguard.scan_push(repo, {})

    def test_a_pushed_ref_is_read_whatever_its_name_holds_and_a_line_that_is_not_one_stops_the_push(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            with open(os.path.join(repo, "word"), "w") as handle:
                handle.write("before\x0cAKIA" + "A" * 16 + "\n")
            git(["add", "word"], repo)
            git(["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "one"], repo)
            sha = gitutil.out(["rev-parse", "HEAD"], cwd=repo)
            for local, remote in (("refs/heads/a\u00a0b", "refs/heads/a\u00a0b"), ("HEAD@{1 day ago}", "refs/heads/x"),
                                  ("refs/heads/a\u2028b", "refs/heads/a\u2028b")):
                self.assertEqual(secretguard.scan_push(repo, {}, "%s %s %s %s\n" % (local, sha, remote, "0" * 40)),
                                 [("an AWS access key", "word")], local)
            for line in ("refs/heads/x %s refs/heads/x\n" % sha, "x\n", " \n", "\n", "\n\n",
                         "refs/heads/x %s refs/heads/x %s\n" % (sha + "0" * 8, "0" * 40), "refs/heads/x %s refs/heads/x %s\n\n" % (sha, "0" * 40)):
                with self.assertRaisesRegex(errors.KitError, "Nothing was scanned"):
                    secretguard.scan_push(repo, {}, line)

    def test_push_requires_a_commit_even_when_pushing_a_tag(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            git(["commit", "--allow-empty", "-qm", "base"], repo)
            base = git(["rev-parse", "HEAD"], repo)
            with open(os.path.join(repo, "word"), "w") as handle:
                handle.write("synthetic test value\n")
            git(["add", "word"], repo)
            git(["commit", "-qm", "sample"], repo)
            for kind, target in (("blob", "HEAD:word"), ("tree", "HEAD^{tree}"), ("commit", "HEAD")):
                git(["tag", kind, target], repo)
                git(["tag", "-a", "-m", "sample", "annotated-" + kind, target], repo)
                for tag in (kind, "annotated-" + kind):
                    tip = git(["rev-parse", "refs/tags/" + tag], repo)
                    for remote in ("0" * 40, base, "a" * 40):
                        line = "refs/tags/%s %s refs/tags/%s %s\n" % (tag, tip, tag, remote)
                        with self.subTest(tag=tag, remote=remote):
                            if kind == "commit":
                                self.assertEqual(secretguard.scan_push(repo, {"TEST": "synthetic test value"}, line),
                                                 [("the value of TEST", "word")])
                            else:
                                with self.assertRaisesRegex(errors.KitError, "git log failed"):
                                    secretguard.scan_push(repo, {}, line)

    def test_a_bad_push_record_reports_only_its_number(self):
        deletion = "(delete) %s refs/heads/x %s\n" % ("0" * 40, "a" * 40)
        with self.assertRaises(errors.KitError) as caught:
            secretguard.scan_push("/repo", {}, deletion + "refs/heads/private-value malformed\n")
        self.assertEqual(str(caught.exception), "cannot read pre-push record 2. Nothing was scanned")

    def test_a_refused_remote_probe_stops_before_log_without_disclosing_output(self):
        key = "AKIA" + "A" * 16
        remote = "b" * 40
        line = "HEAD %s refs/heads/x %s\n" % ("a" * 40, remote)
        refused = subprocess.CompletedProcess([], 1, b"", b"sudo: " + key.encode())
        with mock.patch.object(gitutil.subprocess, "run", return_value=refused) as run, gitutil.as_user("kit-gatekeeper"):
            with self.assertRaisesRegex(errors.KitError, "git rev-parse failed") as caught:
                secretguard.scan_push("/repo", {}, line)
            self.assertNotIn(key, str(caught.exception))
            run.assert_called_once_with(gitutil.git_argv(["rev-parse", "--verify", "--quiet", remote + "^{object}"]),
                                        cwd="/repo", capture_output=True)

    def test_a_path_cannot_stand_in_for_a_missing_revision(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            git(["commit", "--allow-empty", "-qm", "base"], repo)
            open(os.path.join(repo, "missing-head"), "w").close()
            with self.assertRaisesRegex(errors.KitError, "git rev-parse failed"):
                secretguard.scan_range(repo, "HEAD", "missing-head")
            git(["branch", "missing-head"], repo)
            self.assertEqual(secretguard.scan_range(repo, "HEAD", "missing-head"), [])

    def test_range_rejects_options_as_either_revision_and_pins_the_same_tree_for_both_reads(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            git(["commit", "--allow-empty", "-qm", "base"], repo)
            for option in ("--cached", "--quiet", "--", "-p", "--stat"):
                for base, head in ((option, "HEAD"), ("HEAD", option)):
                    with self.assertRaises(errors.KitError):
                        secretguard.scan_range(repo, base, head)
            with open(os.path.join(repo, "word"), "w") as handle:
                handle.write("synthetic test value\n")
            git(["add", "word"], repo)
            git(["commit", "-qm", "add sample"], repo)
            git(["branch", "moving"], repo)
            tip = git(["rev-parse", "HEAD"], repo)
            target = "HEAD^"
            stream = gitutil.private_lines

            def move_before_patch(args, cwd):
                git(["update-ref", "refs/heads/moving", target], repo)
                return stream(args, cwd)

            with mock.patch.object(gitutil, "private_lines", move_before_patch):
                values = {"TEST": "synthetic test value"}
                expected = [("the value of TEST", "word")]
                self.assertEqual(secretguard.scan_range(repo, "HEAD^", "moving", values), expected)
                git(["symbolic-ref", "HEAD", "refs/heads/moving"], repo)
                target = tip
                self.assertEqual(secretguard.scan_working(repo, values), expected)
                git(["update-ref", "HEAD", "HEAD^"], repo)
                with self.subTest(scan="staged"):
                    self.assertEqual(secretguard.scan_staged(repo, values), expected)
                target = "HEAD^"
                with self.subTest(scan="push without hook input"):
                    self.assertEqual(secretguard.scan_push(repo, values), expected)

    def test_missing_tree_id_stops_the_scan(self):
        with mock.patch.object(secretguard, "read_diff", return_value=""):
            with self.assertRaisesRegex(errors.KitError, "did not return a tree ID"):
                secretguard.read_tree_id("/repo", ["write-tree"])

    def test_staged_names_and_contents_come_from_the_same_index(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            with open(os.path.join(repo, "word"), "w") as handle:
                handle.write("synthetic test value\n")
            git(["add", "word"], repo)
            stream = gitutil.private_lines

            def restage_before_patch(args, cwd):
                git(["rm", "--cached", "word"], repo)
                open(os.path.join(repo, "signing.key"), "w").close()
                git(["add", "-f", "signing.key"], repo)
                return stream(args, cwd)

            with mock.patch.object(gitutil, "private_lines", restage_before_patch):
                self.assertEqual(secretguard.scan_staged(repo, {"TEST": "synthetic test value"}),
                                 [("the value of TEST", "word")])
            self.assertEqual(secretguard.scan_staged(repo, {}), [("a secret file name", "signing.key")])

    def test_a_failed_scan_never_quotes_the_diff(self):
        key = "AKIA" + "A" * 16
        for code, user in ((2, contextlib.nullcontext()), (1, gitutil.as_user("kit-gatekeeper"))):
            failed = subprocess.CompletedProcess([], code, b"+" + key.encode(), b"helper: " + key.encode())
            with mock.patch.object(gitutil.subprocess, "run", return_value=failed), user:
                self.check_errors_leave_out(key, "exit %d" % code)

    def check_errors_leave_out(self, key, wanted):
        for scan in (lambda: secretguard.tree_findings("/repo", {}), lambda: secretguard.scan_range("/repo", "main"), lambda: secretguard.scan_staged("/repo", {}),
                     lambda: secretguard.scan_working("/repo", {}), lambda: secretguard.scan_push("/repo", {}),
                     lambda: secretguard.scan_push("/repo", {}, "HEAD %s refs/heads/x %s\n" % ("a" * 40, "b" * 40))):
            with self.assertRaisesRegex(errors.KitError, wanted) as caught:
                scan()
            self.assertNotIn(key, str(caught.exception))

    def test_added_plus_signs_cannot_hide_a_secret_or_replace_the_reported_path(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            key = "AKIA" + "A" * 16
            with open(os.path.join(repo, "word"), "w") as handle:
                handle.write("++ " + key + "\nsecond-value\n")
            git(["add", "word"], repo)
            found = secretguard.scan_staged(repo, {"SECOND": "second-value"})
            self.assertEqual(found, [("an AWS access key", "word"), ("the value of SECOND", "word")])
            self.assertNotIn(key, secretguard.report(found))

    def test_a_partial_patch_that_exits_late_fails_without_showing_its_output(self):
        with tempfile.TemporaryDirectory() as folder:
            helper = os.path.join(folder, "git")
            with open(helper, "w") as handle:
                handle.write("#!/bin/sh\necho private-output\necho private-error >&2\nexit 7\n")
            os.chmod(helper, 0o755)
            with mock.patch.dict(os.environ, {"PATH": folder + os.pathsep + os.environ["PATH"]}):
                for command in ("diff", "log"):
                    args = ["--no-replace-objects", command, "private-ref"]
                    lines = gitutil.private_lines(args, folder)
                    self.assertEqual(next(lines), "private-output")
                    for read in (lambda: next(lines), lambda: gitutil.run_bytes(args, cwd=folder, private=True)):
                        with self.assertRaisesRegex(errors.KitError, "git %s failed .*exit 7" % command) as caught:
                            read()
                        self.assertNotIn("private-", str(caught.exception))
                self.assertNotIn("private-", str(gitutil.private_failure(["private-arg"], 7)))

    def test_push_and_range_read_original_history_with_default_or_custom_grafts(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            git(["commit", "--allow-empty", "-qm", "base"], repo)
            with open(os.path.join(repo, "word"), "w") as handle:
                handle.write("synthetic test value\n")
            open(os.path.join(repo, "sample.key"), "w").close()
            git(["add", "-f", "word", "sample.key"], repo)
            git(["commit", "-qm", "sample"], repo)
            sample = git(["rev-parse", "HEAD"], repo)
            substitute = git(["commit-tree", "HEAD^{tree}", "-m", "same files"], repo)
            git(["rm", "word", "sample.key"], repo)
            git(["commit", "-qm", "remove"], repo)
            head = git(["rev-parse", "HEAD"], repo)
            line = "HEAD %s refs/heads/new %s\n" % (head, "0" * 40)
            expected = [("a secret file name", "sample.key"), ("the value of TEST", "word")]
            for relative in ("custom-grafts", ".git/info/grafts"):
                path = os.path.join(repo, relative)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as handle:
                    handle.write("%s\n%s %s\n" % (head, sample, substitute))
                with mock.patch.dict(os.environ, {"GIT_GRAFT_FILE": path} if relative == "custom-grafts" else {}):
                    values = {"TEST": "synthetic test value"}
                    self.assertEqual(secretguard.scan_push(repo, values, line), expected)
                    self.assertEqual(secretguard.scan_range(repo, sample + "^", sample, values), expected)

    def test_push_reads_original_commits_despite_a_local_replacement(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            git(["commit", "--allow-empty", "-qm", "base"], repo)
            base = git(["rev-parse", "HEAD"], repo)
            with open(os.path.join(repo, "word"), "w") as handle:
                handle.write("synthetic test value\n")
            git(["add", "word"], repo)
            git(["commit", "-qm", "add sample"], repo)
            original = git(["rev-parse", "HEAD"], repo)
            git(["rm", "word"], repo)
            git(["commit", "-qm", "remove sample"], repo)
            head = git(["rev-parse", "HEAD"], repo)
            git(["replace", original, base], repo)
            self.assertNotIn("synthetic test value", git(["log", "-p", base + ".." + head], repo))
            line = "HEAD %s refs/heads/x %s\n" % (head, base)
            self.assertEqual(secretguard.scan_push(repo, {"TEST": "synthetic test value"}, line),
                             [("the value of TEST", "word")])

    def test_patch_prefix_settings_preserve_real_paths_starting_with_b(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            os.mkdir(os.path.join(repo, "b"))
            paths = ["b/credentials", "b/with spaces", "credentials"]
            for path in paths:
                with open(os.path.join(repo, path), "w") as handle:
                    handle.write("synthetic test value\n")
            git(["add"] + paths, repo)
            values = {"TEST": "synthetic test value"}
            expected = [("the value of TEST", path) for path in paths]
            for setting in ("false", "true"):
                git(["config", "diff.noprefix", setting], repo)
                self.assertEqual(secretguard.scan_staged(repo, values), expected)
            git(["commit", "-qm", "add samples"], repo)
            self.assertEqual(secretguard.scan_push(repo, values), expected)

    def test_git_display_settings_cannot_hide_text_even_if_removed_before_push(self):
        for attribute in ("diff=preview", "-diff"):
            with self.subTest(attribute=attribute), tempfile.TemporaryDirectory() as repo:
                git(["init", "-q"], repo)
                git(["config", "diff.preview.textconv", "true"], repo)
                with open(os.path.join(repo, ".gitattributes"), "w") as handle:
                    handle.write("word %s\n" % attribute)
                git(["add", ".gitattributes"], repo)
                git(["commit", "-qm", "set diff attribute"], repo)
                base = git(["rev-parse", "HEAD"], repo)
                with open(os.path.join(repo, "word"), "w") as handle:
                    handle.write("synthetic test value\n")
                git(["add", "word"], repo)
                values = {"TEST": "synthetic test value"}
                expected = [("the value of TEST", "word")]
                self.assertNotIn("synthetic test value", git(["diff", "--cached"], repo))
                self.assertEqual(secretguard.scan_staged(repo, values), expected)
                self.assertEqual(secretguard.scan_working(repo, values), expected)
                git(["commit", "-qm", "add sample"], repo)
                self.assertEqual(secretguard.scan_range(repo, base, values=values), expected)
                git(["rm", "word"], repo)
                git(["commit", "-qm", "remove sample"], repo)
                head = git(["rev-parse", "HEAD"], repo)
                self.assertEqual(secretguard.scan_push(repo, values, "HEAD %s refs/heads/x %s\n" % (head, base)), expected)

    def test_working_scan_before_first_commit_uses_the_empty_tree(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            self.assertEqual(secretguard.scan_working(repo, {}), [])
            with open(os.path.join(repo, "word"), "w") as handle:
                handle.write("ordinary\n")
            git(["add", "word"], repo)
            self.assertEqual(gitutil.working_changes(repo), ["word"])
            self.assertTrue(checks.run_builtin("secrets", checks.Context(repo, None, None)).ok)
            with open(os.path.join(repo, "word"), "a") as handle:
                handle.write("synthetic test value\n")
            values = {"TEST": "synthetic test value"}
            expected = [("the value of TEST", "word")]
            self.assertEqual(secretguard.scan_working(repo, values), expected)
            git(["add", "word"], repo)
            self.assertEqual(secretguard.scan_working(repo, values), expected)
            self.assertEqual(secretguard.scan_staged(repo, values), expected)
            git(["commit", "-qm", "first"], repo)
            self.assertEqual(secretguard.scan_working(repo, values), [])
            git(["checkout", "-q", "--detach"], repo)
            self.assertEqual(secretguard.scan_working(repo, values), [])

    def test_a_branch_with_a_missing_object_is_not_an_unborn_branch(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            ref = git(["symbolic-ref", "HEAD"], repo)
            with open(os.path.join(repo, ".git", ref), "w") as handle:
                handle.write("a" * 40 + "\n")
            with self.assertRaises(errors.KitError):
                secretguard.scan_working(repo, {})

    def test_working_check_reports_each_tracked_and_untracked_secret_filename_once(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            git(["commit", "--allow-empty", "-qm", "base"], repo)
            for path in ("tracked.key", "new.key", "ignored.key"):
                open(os.path.join(repo, path), "w").close()
            with open(os.path.join(repo, ".gitignore"), "w") as handle:
                handle.write("ignored.key\n!new.key\n")
            git(["add", "-f", "tracked.key"], repo)
            checked = checks.run_builtin("secrets", checks.Context(repo, None, None))
            self.assertEqual([line for line in checked.lines if line.startswith("Found ")],
                             ["Found a secret file name in new.key", "Found a secret file name in tracked.key"])
            git(["commit", "-qm", "tracked"], repo)
            git(["rm", "tracked.key"], repo)
            self.assertEqual(secretguard.scan_working(repo, {}), [("a secret file name", "new.key")])

    def test_names_are_scanned_even_without_patch_headers_and_after_removal(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            with open(os.path.join(repo, "ordinary"), "w") as handle:
                handle.write("sample\n")
            git(["add", "ordinary"], repo)
            git(["commit", "-qm", "base"], repo)
            base = git(["rev-parse", "HEAD"], repo)
            git(["mv", "ordinary", "renamed.key"], repo)
            with open(os.path.join(repo, "binary.p12"), "wb") as handle:
                handle.write(b"\x00sample")
            empty = "empty\nfile.pem"
            open(os.path.join(repo, empty), "wb").close()
            git(["add", "-f", "binary.p12", empty], repo)
            names = ["binary.p12", empty, "renamed.key"]
            expected = [("a secret file name", path) for path in names]
            self.assertEqual(secretguard.scan_staged(repo, {}), expected)
            self.assertEqual(secretguard.scan_working(repo, {}), expected)
            git(["commit", "-qm", "add and rename"], repo)
            self.assertEqual(secretguard.scan_range(repo, base), expected)
            git(["rm"] + names, repo)
            self.assertEqual(secretguard.scan_staged(repo, {}), [])
            git(["commit", "-qm", "remove"], repo)
            head = git(["rev-parse", "HEAD"], repo)
            for remote in (base, "a" * 40, "0" * 40):
                line = "HEAD %s refs/heads/x %s\n" % (head, remote)
                self.assertEqual(secretguard.scan_push(repo, {}, line), expected)

    def test_a_merge_does_not_reintroduce_a_secret_already_on_the_destination(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            git(["commit", "--allow-empty", "-qm", "base"], repo)
            git(["branch", "side"], repo)
            with open(os.path.join(repo, "word"), "w") as handle:
                handle.write("AKIA" + "A" * 16 + "\n")
            git(["add", "word"], repo)
            git(["commit", "-qm", "destination"], repo)
            destination = git(["rev-parse", "HEAD"], repo)
            git(["checkout", "-q", "side"], repo)
            git(["commit", "--allow-empty", "-qm", "side"], repo)
            git(["merge", "-q", "--no-edit", destination], repo)
            line = "HEAD %s refs/heads/x %s\n" % (git(["rev-parse", "HEAD"], repo), destination)
            self.assertEqual(secretguard.scan_push(repo, {}, line), [])

    def test_the_same_additions_are_found_in_all_scans_even_in_a_merge(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            git(["config", "log.diffMerges", "first-parent"], repo)
            git(["config", "diff.noprefix", "true"], repo)
            git(["config", "diff.preview.textconv", "true"], repo)
            with open(os.path.join(repo, ".gitattributes"), "w") as handle:
                handle.write("binary -diff\npreview diff=preview\n")
            git(["add", ".gitattributes"], repo)
            git(["commit", "-qm", "base"], repo)
            git(["branch", "side"], repo)
            git(["commit", "--allow-empty", "-qm", "first parent"], repo)
            first = git(["rev-parse", "HEAD"], repo)
            git(["checkout", "-q", "side"], repo)
            git(["commit", "--allow-empty", "-qm", "second parent"], repo)
            git(["merge", "--no-commit", first], repo)
            os.mkdir(os.path.join(repo, "b"))
            paths = ["b/with spaces", "binary", "ordinary", "preview"]
            for path in paths:
                with open(os.path.join(repo, path), "wb") as handle:
                    handle.write(b"++ synthetic test value\n")
            git(["add"] + paths, repo)
            values = {"TEST": "synthetic test value"}
            expected = [("the value of TEST", path) for path in paths]
            self.assertEqual(secretguard.scan_working(repo, values), expected)
            self.assertEqual(secretguard.scan_staged(repo, values), expected)
            git(["commit", "-qm", "merge"], repo)
            self.assertEqual(secretguard.scan_range(repo, first, values=values), expected)
            git(["rm"] + paths, repo)
            git(["commit", "-qm", "remove"], repo)
            head = git(["rev-parse", "HEAD"], repo)
            for remote in (first, "a" * 40, "0" * 40):
                line = "HEAD %s refs/heads/x %s\n" % (head, remote)
                self.assertEqual(secretguard.scan_push(repo, values, line), expected, remote)

    def test_a_merge_addition_after_a_blank_line_survives_display_settings_and_later_removal(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            path = os.path.join(repo, "word")
            with open(path, "w") as handle:
                handle.write("a\nx\nb\n")
            git(["add", "word"], repo)
            git(["commit", "-qm", "base"], repo)
            git(["branch", "side"], repo)
            git(["commit", "--allow-empty", "-qm", "first parent"], repo)
            first = git(["rev-parse", "HEAD"], repo)
            git(["checkout", "-q", "side"], repo)
            with open(path, "w") as handle:
                handle.write("a\n\nb\n")
            git(["commit", "-qm", "blank line", "word"], repo)
            git(["merge", "--no-commit", first], repo)
            with open(path, "a") as handle:
                handle.write("synthetic test value\n")
            git(["commit", "-qm", "merge", "--include", "word"], repo)
            git(["rm", "word"], repo)
            git(["commit", "-qm", "remove"], repo)
            line = "HEAD %s refs/heads/x %s\n" % (git(["rev-parse", "HEAD"], repo), first)
            for setting in ("true", "false"):
                git(["config", "diff.suppressBlankEmpty", setting], repo)
                git(["config", "diff.interHunkContext", "10"], repo)
                self.assertEqual(secretguard.scan_push(repo, {"TEST": "synthetic test value"}, line),
                                 [("the value of TEST", "word")])

    def test_quoted_patch_paths_match_the_filename_scan(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            paths = ['tab\t"quoted"\\file.key', "line\nbreak.key", "word-中.key", "space here.key"]
            for path in paths:
                with open(os.path.join(repo, path), "w") as handle:
                    handle.write("synthetic test value\n")
            git(["add", "-f"] + paths, repo)
            expected = sorted((what, path) for path in paths for what in ("a secret file name", "the value of TEST"))
            for setting in ("true", "false"):
                git(["config", "core.quotePath", setting], repo)
                self.assertEqual(secretguard.scan_staged(repo, {"TEST": "synthetic test value"}), expected)

    def test_unexpected_merge_patch_format_stops_the_scan(self):
        with self.assertRaisesRegex(errors.KitError, "patch header"):
            secretguard.diff_findings(["@@@ -1 -1 +1 @@@"], {})

    def test_inherited_matches_on_different_lines_do_not_add_up_to_a_new_secret(self):
        header = ["commit merge left right", "diff --git word word", "+++ word"]
        left = header + ["@@ -1 +1,3 @@", " sample", "+middle", "+sample"]
        right = header + ["@@ -1 +1,3 @@", "+sample", "+middle", " sample"]
        self.assertEqual(secretguard.diff_findings(left + right, {"OLD": "sample", "NEW": "middle"}),
                         [("the value of NEW", "word")])

    def test_a_push_over_a_remote_commit_this_clone_lacks_is_still_scanned(self):
        with tempfile.TemporaryDirectory() as repo:
            git(["init", "-q"], repo)
            with open(os.path.join(repo, "word"), "w") as handle:
                handle.write("AKIA" + "A" * 16 + "\n")
            git(["add", "word"], repo)
            git(["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "one"], repo)
            git(["update-ref", "refs/remotes/private/x", "HEAD"], repo)
            git(["config", "log.showRoot", "false"], repo)
            git(["rm", "word"], repo)
            git(["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "remove"], repo)
            head = gitutil.out(["rev-parse", "HEAD"], cwd=repo)
            update = "refs/heads/x %s refs/heads/x " % head
            self.assertEqual(secretguard.scan_push(repo, {}, update + "a" * 40 + "\n"), [("an AWS access key", "word")])
            self.assertEqual(secretguard.scan_push(repo, {}, update + head + "\n"), [])


class AgentTokenProblemTest(unittest.TestCase):
    def test_status_shows_why_a_saved_token_does_not_count(self):
        home = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"HOME": home}):
            os.environ.pop(github.AGENT_TOKEN_VAR, None)
            self.assertEqual(setupcmd.agent_token_and_problem(), ("", ""))
            path = os.path.join(home, ".config", "kit", "agent-token")
            setupcmd.write_private(path, "tok-123\n")
            self.assertEqual(setupcmd.agent_token_and_problem(), ("tok-123", ""))
            os.chmod(path, 0o644)
            item = setupcmd.agent_items(None, None, offline=True)[0]
        self.assertEqual(item.state, "missing")
        self.assertIn("chmod 600", item.detail)


class HostJoinDryRunTest(unittest.TestCase):
    def test_dry_run_makes_no_key_and_runs_nothing(self):
        host = mock.Mock(users=lambda: {"gatekeeper": "kit-gatekeeper"}, repos=lambda: [])
        args = types.SimpleNamespace(agent_user="kit-agent", dry_run=True)
        with mock.patch.object(setupcmd.hostmod, "load", return_value=host), \
                mock.patch.object(setupcmd.subprocess, "run") as run, \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(setupcmd.cmd_host_join(args), 0)
        run.assert_not_called()
        self.assertIn("host keygen", out.getvalue())


class OwnerCloneStatusTest(unittest.TestCase):
    def test_the_agent_rows_show_only_on_a_machine_with_the_agents_token(self):
        work, home = tempfile.mkdtemp(), tempfile.mkdtemp()
        git(["init", "-q", "-b", "main"], work)
        with open(os.path.join(work, "kit-settings"), "w") as handle:
            handle.write("role owner github=o\n")
        env = dict(harness.fake_os_users(home, admin=False), HOME=home)
        cwd = os.getcwd()
        os.chdir(work)
        try:
            with mock.patch.dict(os.environ, env), \
                    mock.patch.object(setupcmd.hostmod, "config_path", return_value=os.path.join(home, "no-host-config")):
                os.environ.pop(github.AGENT_TOKEN_VAR, None)
                self.assertNotIn("Agent", {item.area for item in setupcmd.collect(offline=True)})
                setupcmd.write_private(os.path.join(home, ".config", "kit", "agent-token"), "tok\n")
                self.assertIn("Agent", {item.area for item in setupcmd.collect(offline=True)})
        finally:
            os.chdir(cwd)


class OfflineStatusTest(unittest.TestCase):
    def test_offline_status_does_not_ask_github_who_the_token_is(self):
        settings = features.load_text("role     agent  github=bot\n")
        with mock.patch.object(setupcmd, "agent_token", return_value="tok"), \
                mock.patch.object(setupcmd, "client", side_effect=AssertionError("asked GitHub")):
            names = [item.name for item in setupcmd.agent_items(None, settings, offline=True)]
        self.assertIn("agent token", names)
        self.assertFalse([n for n in names if "logs in" in n])

    def test_a_feature_with_no_on_state_is_not_listed_as_off(self):
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, "App.xcodeproj"))
        items = setupcmd.project_items(root, features.load_text("role     owner  github=boss\nrole     agent  github=bot\n"))
        self.assertFalse([i for i in items if "iOS" in i.name])


if __name__ == "__main__":
    unittest.main()
