"""Release 2 "done when": a planted bug in a feature the Owner marked required turns the PR red and shows in the
evidence. Plus: advisory proofs, retry-once and flaky flags, graduation to required, property seeds, the author's
test-drive in the PR body, the glossary rule, the old-code report and the iOS screenshot helper."""
import json
import os
import stat
import tempfile
import unittest

from harness import Sandbox, SandboxTest, git, require_sudo_nobody

GREET = """#!/bin/sh
# proof: run the app the way a user does and keep what they would see
out=$(python3 app/main.py)
echo "$out" > "$KIT_EVIDENCE_DIR/output.log"
printf 'CLI\\n$ python3 app/main.py\\n%s\\n' "$out" > "$KIT_EVIDENCE_DIR/journey.txt"
printf '\\211PNG\\r\\n\\032\\nfake' > "$KIT_EVIDENCE_DIR/screen.png"
printf 'flowchart LR\\n  user --> app\\n' > "$KIT_EVIDENCE_DIR/flow.mmd"
echo "app said: $out"
[ "$out" = hello ] || { echo "expected hello"; exit 1; }
"""
ABOUT = """#!/bin/sh
[ -f app/about.txt ] || { echo 'no about page'; exit 1; }
printf 'CLI\\n$ cat app/about.txt\\n' > "$KIT_EVIDENCE_DIR/journey.txt"
cat app/about.txt >> "$KIT_EVIDENCE_DIR/journey.txt"
"""
FLAKY = "#!/bin/sh\nm=\"$KIT_EVIDENCE_DIR/../.tried\"\n[ -f \"$m\" ] || { touch \"$m\"; echo 'first try fails'; exit 1; }\necho ok\n"
GLOSSARY = "# Glossary\n\n- **greets the user**: the app says hello.\n- **shows the about page**: about text.\n- **retries the upload**: tries twice.\n"
FEATURES = ('feature "greets the user"  proof="sh tests/proofs/greet.sh"  required=yes  suite=app\n'
            'feature "shows the about page"  proof="sh tests/proofs/about.sh"  suite=app\n'
            'feature "retries the upload"  proof="sh tests/proofs/flaky.sh"\n'
            'property "main runs for any seed"  run="test \\"$KIT_SEED\\" -ne 7"  runs=5\n')
FILES = {"tests/proofs/greet.sh": GREET, "tests/proofs/about.sh": ABOUT, "tests/proofs/flaky.sh": FLAKY,
         "docs/GLOSSARY.md": GLOSSARY}


def touch(*proofs):
    """Files that change these proof scripts, so a PR touches their features (a PR runs only the features it touches)."""
    return {"tests/proofs/%s" % name: FILES["tests/proofs/%s" % name] + "true\n" for name in proofs}


def comment(sb, number, marker):
    found = sb.fake("x").find_comment("org/app", number, marker)
    return found["body"] if found else ""


class ProofGateTest(SandboxTest):
    extra_settings = FEATURES + "option   proof-min-runs  1\n"
    extra_files = FILES

    def test_planted_bug_in_a_required_feature_the_pr_touches_turns_the_pr_red_and_shows_in_the_evidence(self):
        sb = self.sb
        sb.branch("bug")
        sb.commit(dict(touch("greet.sh"), **{"app/main.py": "print('helo')\n"}), "Tidy the greeting")
        number = sb.open_pr("Tidy the greeting")
        result = sb.poll()
        self.assertEqual(result["checked"], [{"pr": number, "ok": False}], result)
        status = comment(sb, number, "<!-- kit:status -->")
        self.assertIn("FAIL **proofs**", status)
        evidence = comment(sb, number, "<!-- kit:evidence -->")
        gh = sb.fake("agent")
        body = gh.get_pr("org/app", number)["body"]
        for marker in ("<!-- kit:status -->", "<!-- kit:evidence -->"):
            ident = gh.find_comment("org/app", number, marker)["id"]
            self.assertIn("https://github.com/org/app/pull/%d#issuecomment-%d" % (number, ident), body)
        self.assertNotIn("results pending", body)
        self.assertIn("**greets the user** (required): **FAILS**", evidence)
        self.assertIn("app said: helo", evidence)
        self.assertIn("```mermaid", evidence)
        ref_commit = git(["rev-parse", "refs/kit/evidence/pr-%d" % number], sb.base)
        self.assertIn("https://github.com/org/app/blob/%s/greets-the-user/screen.png?raw=true" % ref_commit, evidence)
        self.assertEqual(git(["show", "%s:greets-the-user/output.log" % ref_commit], sb.base), "helo")
        self.assertFalse(git(["for-each-ref", "refs/kit/pass-certificates/"], sb.base), "no certificate for a red PR")

    def test_advisory_failure_is_a_note_and_a_flaky_pass_is_flagged(self):
        sb = self.sb
        sb.branch("fine")
        sb.commit(dict(touch("greet.sh", "about.sh", "flaky.sh"), **{"app/util.py": "X = 1\n"}), "Add a helper")
        number = sb.open_pr("Add a helper")
        result = sb.poll()
        self.assertEqual(result["checked"], [{"pr": number, "ok": True}], result)
        evidence = comment(sb, number, "<!-- kit:evidence -->")
        self.assertIn("**shows the about page** (advisory): **FAILS**", evidence)
        self.assertIn("**retries the upload** (advisory): command passed, retried once (flaky)", evidence)
        self.assertIn("**greets the user** (required): works", evidence)
        self.assertIn("flagged flaky", evidence)

    def test_a_proof_with_enough_green_runs_becomes_required(self):
        sb = self.sb
        sb.branch("about")
        sb.commit(dict(touch("about.sh"), **{"app/about.txt": "about us\n"}), "Add the about page")
        first = sb.open_pr("Add the about page")
        self.assertEqual(sb.poll()["checked"], [{"pr": first, "ok": True}])
        sb.approve(first)
        self.assertIn(first, sb.poll()["merged"])
        sb.branch("drop-about")
        git(["rm", "-q", "app/about.txt"], sb.agent)
        sb.commit({"tests/proofs/about.sh": FILES["tests/proofs/about.sh"] + "true\ntrue\n"}, "Drop the about page")
        second = sb.open_pr("Drop the about page")
        self.assertEqual(sb.poll()["checked"], [{"pr": second, "ok": False}], "one green run on main (proof-min-runs 1) makes it required")
        self.assertIn("**shows the about page** (required): **FAILS**", comment(sb, second, "<!-- kit:evidence -->"))
        flaky = json.loads(sb.kit_run(["flaky", "--json"], sb.agent, "agent").stdout)
        about = [f for f in flaky if f["feature"] == "shows the about page"][0]
        self.assertEqual((about["runs"], about["green"], about["required"]), (1, 1, True))


class AgentSideTest(SandboxTest):
    extra_settings = FEATURES
    extra_files = FILES

    def test_test_drive_saves_evidence_reports_the_seed_and_kit_pr_puts_it_in_the_body(self):
        sb = self.sb
        sb.branch("drive")
        sb.commit({"app/about.txt": "about\n"}, "About page")
        out = sb.kit_run(["test-drive", "--all", "--seed", "7"], sb.agent, "agent", check=False)
        self.assertEqual(out.returncode, 0, "only advisory proofs fail: " + out.stdout)
        self.assertIn("seed 7; reproduce with `kit test-drive --feature 'main runs for any seed' --seed 7`", out.stdout)
        self.assertTrue(os.path.isfile(os.path.join(sb.agent, ".kit/evidence/greets-the-user/screen.png")))
        self.assertEqual(git(["status", "--porcelain"], sb.agent), "", "evidence is git-ignored")
        number = sb.open_pr("About page")
        body = sb.fake("agent").get_pr("org/app", number)["body"]
        self.assertIn("## Testing and evidence", body)
        self.assertIn("[View the author's test output and files]", body)
        self.assertIn('feature "greets the user": works', body)
        one = sb.kit_run(["test-drive", "--feature", "greets the user"], sb.agent, "agent")
        self.assertNotIn("about page", one.stdout)

    def test_a_code_change_after_test_drive_makes_its_evidence_stale(self):
        sb = self.sb
        sb.branch("stale")
        sb.commit({"app/about.txt": "about\n"}, "About page")
        sb.kit_run(["test-drive", "--all"], sb.agent, "agent", check=False)
        sb.commit({"app/main.py": "print('hello')\nprint('more')\n"}, "More output")
        number = sb.open_pr("About page")
        body = sb.fake("agent").get_pr("org/app", number)["body"]
        self.assertIn("Stale: it ran on another commit", body)
        self.assertNotIn("Feature proof with evidence: applied (kit test-drive", body)

    def test_planted_bug_fails_test_drive_locally(self):
        sb = self.sb
        sb.branch("bug")
        sb.commit({"app/main.py": "print('helo')\n"}, "bug")
        out = sb.kit_run(["test-drive", "--feature", "greets the user"], sb.agent, "agent", check=False)
        self.assertEqual(out.returncode, 1)
        self.assertIn('feature "greets the user": FAILS', out.stdout)
        self.assertIn("expected hello", out.stdout)

    def test_old_code_report_lists_code_no_test_names(self):
        sb = self.sb
        sb.branch("report")
        sb.commit({"app/billing.py": "X = 1\n"}, "billing")
        report = json.loads(sb.kit_run(["report", "tests", "--json"], sb.agent, "agent").stdout)
        app = [r for r in report if r["suite"] == "app"][0]
        self.assertIn("app/billing.py", app["untested"])
        self.assertNotIn("app/main.py", app["untested"], "tests/run.sh and the greet proof name main")
        self.assertIn("greets the user", app["features"])

    def test_ios_screenshot_lands_in_the_evidence_folder(self):
        sb = self.sb
        bin_dir = os.path.join(sb.dir, "fakebin")
        os.makedirs(bin_dir)
        fake = os.path.join(bin_dir, "xcrun")
        with open(fake, "w") as handle:
            handle.write('#!/bin/sh\necho "xcrun $*" >> "%s/xcrun.log"\nfor last; do :; done\nprintf png > "$last"\n' % sb.dir)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)
        evidence = tempfile.mkdtemp(dir=sb.dir)
        path = os.environ["PATH"]
        sb.kit_run(["ios", "screenshot", "home screen"], sb.agent, "agent", PATH=bin_dir + ":" + path, KIT_EVIDENCE_DIR=evidence)
        self.assertTrue(os.path.isfile(os.path.join(evidence, "home-screen.png")))
        with open(os.path.join(sb.dir, "xcrun.log")) as handle:
            self.assertIn("xcrun simctl io booted screenshot", handle.read())
        missing = sb.kit_run(["ios", "screenshot", "x"], sb.agent, "agent", check=False, PATH=path)
        self.assertIn("KIT_EVIDENCE_DIR is not set", missing.stderr)


class GlossaryTest(SandboxTest):
    extra_settings = 'feature "pays the bill"  proof="true"\n'

    def test_a_feature_missing_from_the_glossary_fails_the_quick_check(self):
        sb = self.sb
        sb.branch("g")
        sb.commit({"app/x.py": "X = 1\n"}, "x")
        out = sb.kit_run(["check", "--level", "instant"], sb.agent, "agent", check=False)
        self.assertEqual(out.returncode, 1)
        self.assertIn('feature "pays the bill" is not in docs/GLOSSARY.md', out.stdout)


class RunnerUserEvidenceTest(SandboxTest):
    """Evidence written by the separate runner user reaches the Gatekeeper's comment. Needs `sudo -n -u nobody`."""
    runner_user = "nobody"
    extra_settings = 'feature "greets the user"  proof="sh tests/proofs/greet.sh"  required=yes\n'
    extra_files = FILES

    def setUp(self):
        require_sudo_nobody(self)
        super().setUp()

    def test_runner_users_evidence_is_published(self):
        sb = self.sb
        sb.branch("ok")
        sb.commit(dict(touch("greet.sh"), **{"app/y.py": "Y = 1\n"}), "y")
        number = sb.open_pr("y")
        self.assertEqual(sb.poll()["checked"], [{"pr": number, "ok": True}])
        ref_commit = git(["rev-parse", "refs/kit/evidence/pr-%d" % number], sb.base)
        self.assertEqual(git(["show", "%s:greets-the-user/output.log" % ref_commit], sb.base), "hello")


class DashboardFlakyTest(unittest.TestCase):
    def test_a_flagged_proof_shows_on_the_dashboard(self):
        from kit import dashboard
        page = dashboard.render_html({"queues": {}, "logs": [], "health": {}, "hosts": {}, "repos": [
            {"repo": "org/app", "flaky": [{"feature": "retries the upload", "flagged": True},
                                          {"feature": "greets the user", "flagged": False}]}]})
        self.assertIn("Flaky (retries over the limit):</b> retries the upload", page)
        self.assertNotIn("greets the user", page)
