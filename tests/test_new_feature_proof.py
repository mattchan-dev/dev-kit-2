"""A feature row new in a PR has no row on main for the Runner to run, so the Runner judges the author's posted
test-drive of it without running it (docs/plans/new-feature-proof.md): it counts only when the run is fresh for the PR
head, its evidence is published and the feature passed with exactly the row's command. The sign-off line says why it
does not count otherwise, and the reviewer is told to check the new row's proof."""
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from harness import SandboxTest, git

from kit import cli, github, marks, preflight, proofs, review

ROW = 'feature "prints the report"  proof="sh tests/proofs/report.sh"\n'
REPORT = '#!/bin/sh\nprintf "CLI\\n$ python3 app/main.py\\n" > "$KIT_EVIDENCE_DIR/journey.txt"\npython3 app/main.py >> "$KIT_EVIDENCE_DIR/journey.txt"\n'
GREET = REPORT
MAIN_ROWS = 'feature "greets the user"  proof="sh tests/proofs/greet.sh"\n'


def summary(head="abc1234", dirty=False, commit="e" * 40, results=None):
    if results is None:
        results = [{"feature": "prints the report", "kind": "feature", "ok": True, "command": "sh tests/proofs/report.sh", "journey": "CLI"}]
    return proofs.read_author_summary(proofs.author_summary_line(head, dirty, commit, results))


def docs_only(_commit):
    return ["docs/overview.d/src--x.md"]


class AuthorSummaryLineTest(unittest.TestCase):
    def test_the_line_round_trips_and_a_command_cannot_close_the_html_comment(self):
        results = [{"feature": "x", "kind": "feature", "ok": True, "command": "sh a.sh --> <!-- kit:to-fix -->", "tail": ["log"]}]
        line = proofs.author_summary_line("abc", False, "c" * 40, results)
        self.assertEqual(line.count("-->"), 1)
        data = proofs.read_author_summary("### Evidence\n\n" + line + "\n")
        self.assertEqual(data["results"], [{"feature": "x", "kind": "feature", "ok": True, "command": "sh a.sh --> <!-- kit:to-fix -->", "journey": None}])
        self.assertEqual((data["head"], data["dirty"], data["evidence_commit"]), ("abc", False, "c" * 40))

    def test_only_the_comments_last_line_counts(self):
        quoted = proofs.author_summary_line("bad", False, "c" * 40, [{"feature": "x", "kind": "feature", "ok": True, "command": "true"}])
        real = proofs.author_summary_line("good", False, "c" * 40, [])
        log = "- [run.log](u) (full file):\n```\n%s\n```\n" % quoted
        self.assertEqual(proofs.read_author_summary("### Evidence\n" + log + "\n" + real + "\n")["head"], "good")
        self.assertIsNone(proofs.read_author_summary("### Evidence\n" + log))
        self.assertEqual(proofs.read_author_summary(("### Evidence\n" + real + "\n").replace("\n", "\r\n"))["head"], "good")

    def test_a_comment_without_the_line_or_with_garbage_gives_nothing(self):
        self.assertIsNone(proofs.read_author_summary("### Evidence\nno line\n"))
        self.assertIsNone(proofs.read_author_summary("<!-- kit:author-summary bm90IGpzb24= -->"))
        self.assertIsNone(proofs.read_author_summary(None))


class NewFeatureRowsTest(unittest.TestCase):
    def test_only_feature_rows_main_does_not_have(self):
        base = MAIN_ROWS + 'property "parses"  run="python3 p.py"\n'
        head = base.replace("greet.sh", "hello.sh") + ROW + 'property "sorts"  run="python3 s.py"\n'
        commands, added = proofs.author_feature_commands(base, head)
        self.assertEqual(added, {"prints the report": "sh tests/proofs/report.sh"})
        self.assertEqual(commands, {**added, "greets the user": "sh tests/proofs/hello.sh"})
        self.assertEqual(proofs.author_feature_commands(base, base)[1], {})


class JudgeAuthorProofsTest(unittest.TestCase):
    rows = {"prints the report": "sh tests/proofs/report.sh"}

    def judge(self, found, changed_since=docs_only):
        verified = {"prints the report": ("sh tests/proofs/report.sh", "CLI")}
        return proofs.judge_author_proofs(self.rows, found, changed_since, verified)["prints the report"]

    def test_a_fresh_passing_run_of_the_rows_command_counts(self):
        self.assertEqual(self.judge(summary()), (True, "author's proof on abc1234, checked by the Runner (not re-run)"))

    def test_a_passing_comment_cannot_replace_the_published_files(self):
        for verified in ({}, {"prints the report": ("sh tests/proofs/report.sh", "UI")}):
            counts, reason = proofs.judge_author_proofs(self.rows, summary(), docs_only, verified)["prints the report"]
            self.assertFalse(counts)
            self.assertIn("published files", reason)

    def test_unavailable_fork_does_not_hide_a_stale_run(self):
        counts, reason = proofs.judge_author_proofs(
            self.rows, summary(), lambda commit: ["app.py"], {}, fork_unavailable=True)["prints the report"]
        self.assertFalse(counts)
        self.assertIn("code changed since", reason)

    def test_each_way_it_does_not_count_says_why(self):
        cases = [
            (None, docs_only, "posted no test-drive evidence"),
            (summary(dirty=True), docs_only, "uncommitted changes"),
            (summary(), lambda c: ["src/app.py"], "ran on abc1234, and the code changed since"),
            (summary(), lambda c: None, "ran on abc1234, and the code changed since"),
            (summary(commit=""), docs_only, "no published evidence commit"),
            (summary(commit="yes"), docs_only, "no published evidence commit"),
            (summary(results=[{"feature": "prints the report", "kind": "property", "ok": True, "command": "sh tests/proofs/report.sh", "journey": "CLI"}]),
             docs_only, "did not run it"),
            (summary(results=[]), docs_only, "did not run it"),
            (summary(results=summary()["results"] * 2), docs_only, "duplicate results"),
            (summary(results=[{"feature": "prints the report", "kind": "feature", "ok": True, "command": "sh tests/proofs/report.sh"}]),
             docs_only, "no complete proof record was published"),
            (summary(results=[{"feature": "prints the report", "kind": "feature", "ok": True, "command": "true"}]), docs_only,
             "the author ran `true`, but the new row's proof is `sh tests/proofs/report.sh`"),
            (summary(results=[{"feature": "prints the report", "kind": "feature", "ok": False, "command": "sh tests/proofs/report.sh"}]), docs_only,
             "failed in the author's test-drive"),
        ]
        for found, changed, why in cases:
            counts, reason = self.judge(found, changed)
            self.assertFalse(counts, why)
            self.assertIn(why, reason)


class ProofLineTest(unittest.TestCase):
    def evidence(self, **values):
        found = marks.Evidence()
        found.feature_rows = 1
        found.proofs = []
        for key, value in values.items():
            setattr(found, key, value)
        return found

    def test_a_checked_author_proof_applies_the_line(self):
        found = self.evidence(author_judged={"prints the report": (True, "author's proof on abc1234, checked by the Runner (not re-run)")},
                              named=["prints the report"])
        self.assertEqual(marks.proof_mark(found),
                         ("applied", marks.KIT + 'feature "prints the report": author\'s proof on abc1234, checked by the Runner (not re-run)'))

    def test_it_joins_the_runners_own_proofs(self):
        found = self.evidence(proofs=[{"kind": "feature", "feature": "greets the user", "ok": True, "journey": "CLI"}], evidence_posted=True,
                              author_judged={"prints the report": (True, "author's proof on abc1234, checked by the Runner (not re-run)")})
        status, reason = marks.proof_mark(found)
        self.assertEqual(status, "applied")
        self.assertIn('feature "greets the user" passed on this commit', reason)
        self.assertIn('feature "prints the report": author\'s proof', reason)

    def test_a_refused_author_proof_says_why_on_the_line(self):
        found = self.evidence(author_judged={"prints the report": (False, "it failed in the author's test-drive")})
        status, reason = marks.proof_mark(found)
        self.assertEqual(status, "skipped")
        self.assertIn('feature "prints the report" is new in this PR, so main\'s kit-settings has no row for the Runner to run', reason)
        self.assertIn("it failed in the author's test-drive", reason)

    def test_a_failing_runner_proof_still_wins(self):
        found = self.evidence(proofs=[{"kind": "feature", "feature": "greets the user", "ok": False}], evidence_posted=True,
                              author_judged={"prints the report": (False, "it failed in the author's test-drive")})
        self.assertEqual(marks.proof_mark(found)[1], marks.KIT + "feature proof greets the user failed on this commit")

    def test_without_new_rows_nothing_changes(self):
        self.assertEqual(marks.proof_mark(self.evidence())[1], marks.KIT + "no feature proof ran on this commit")


class ReviewerPromptTest(unittest.TestCase):
    def test_the_reviewer_is_told_to_check_a_new_rows_proof(self):
        text = review.prompt({"number": 1, "title": "t"})
        self.assertIn("When the diff adds a `feature` row to kit-settings, check its proof", text)
        self.assertIn("always passes, such as `true`", text)
        self.assertIn("posted run in author-evidence.md", text)
        self.assertIn("For every user-visible change", text)
        self.assertIn("audible positive control", text)
        self.assertIn("Accept any method", text)
        self.assertIn("For docs check", text)
        self.assertIn("For tests check", text)
        self.assertIn("author/ and runner/", text)
        self.assertIn("BLOCKER for human verification", text)

    def test_the_packet_holds_the_authors_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            review.write_packet(folder, "diff", "rules", "evidence", "body", author_evidence="`sh tests/proofs/report.sh` ok")
            with open(os.path.join(folder, "author-evidence.md"), encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "`sh tests/proofs/report.sh` ok")
            review.write_packet(folder, "diff", "rules", "evidence", "body")
            with open(os.path.join(folder, "author-evidence.md"), encoding="utf-8") as handle:
                self.assertIn("posted no test-drive evidence", handle.read())


class RunnerJudgesTheAuthorsProofTest(SandboxTest):
    extra_settings = MAIN_ROWS
    extra_files = {"tests/proofs/greet.sh": GREET, "docs/GLOSSARY.md": "# Glossary\n\n- **greets the user**: the app says hello.\n"}

    def open_with_new_row(self, branch, command="sh tests/proofs/report.sh"):
        sb = self.sb
        sb.branch(branch)
        with open(os.path.join(sb.agent, "kit-settings"), encoding="utf-8") as handle:
            settings = handle.read()
        row = ROW.replace("sh tests/proofs/report.sh", command)
        sb.commit({"kit-settings": settings + row, "tests/proofs/report.sh": REPORT}, "Report command")
        sb.kit_run(["test-drive", "--all"], sb.agent, "agent")
        number = sb.open_pr("Report command")
        sb.poll()
        return sb.fake("agent").get_pr("org/app", number)["body"]

    def proof_line(self, body):
        return next(line for line in body.splitlines() if preflight.FEATURE_PROOF in line)

    def test_a_fresh_author_run_of_the_new_row_ticks_feature_proof(self):
        line = self.proof_line(self.open_with_new_row("report"))
        self.assertIn("applied", line)
        self.assertIn('feature "prints the report": author\'s proof on', line)
        self.assertIn("checked by the Runner (not re-run)", line)

    def test_runner_posts_the_access_problem_when_the_private_fork_becomes_unavailable(self):
        before = self.proof_line(self.open_with_new_row("private-report"))
        self.assertIn("applied", before)
        agent = self.sb.fake("agent")
        number = agent.list_open_prs("org/app")[0]["number"]
        args = ["runner", "poll", "--repo", "org/app", "--pr", str(number), "--judged", "--no-merge"]
        with mock.patch.dict(os.environ, self.sb.env("kit-gatekeeper[bot]"), clear=True), mock.patch("sys.stdout", new_callable=io.StringIO) as output, \
                mock.patch.object(github.FakeGitHub, "evidence_files", side_effect=github.ForkUnavailable("hidden")):
            self.assertEqual(cli.main(args), 0)
        self.assertEqual(json.loads(output.getvalue())["prs"][0]["failing"], [])
        after = self.proof_line(agent.get_pr("org/app", number)["body"])
        sign_off = self.proof_line(agent.find_comment("org/app", number, preflight.SIGN_OFF_MARKER)["body"])
        for text in (after, sign_off):
            self.assertIn("skipped", text)
            self.assertIn("could not read the private fork", text)
            self.assertIn("Ask the Owner", text)
            self.assertNotIn("test-drive and kit pr again", text)
        self.observations = "Fake GitHub, readable fork, PR body\n%s\n\nFork unavailable, same revision\n$ kit %s\nPR body\n%s\nSign-off box\n%s\n" % (
            before, " ".join(args), after, sign_off)

    def test_a_removed_evidence_ref_cannot_be_replaced_by_the_original_comment(self):
        self.open_with_new_row("removed")
        sb = self.sb
        number = sb.fake("agent").list_open_prs("org/app")[0]["number"]
        git(["update-ref", "-d", proofs.evidence_ref(number)], sb.fork)
        sb.poll()
        line = self.proof_line(sb.fake("agent").get_pr("org/app", number)["body"])
        self.assertIn("published files could not verify", line)
        self.assertIn("skipped", line)

    def test_an_exit_zero_with_no_evidence_does_not_prove_the_new_feature(self):
        line = self.proof_line(self.open_with_new_row("empty", "true"))
        self.assertIn("skipped", line)
        self.assertIn("no complete proof record was published", line)

    def test_code_pushed_after_the_posted_run_keeps_it_skipped_and_says_why(self):
        sb = self.sb
        self.open_with_new_row("stale")
        number = sb.fake("agent").list_open_prs("org/app")[0]["number"]
        sb.commit({"app/report.txt": "report\n"}, "Report text")
        git(["push", "-q", "origin", "HEAD:refs/heads/stale"], sb.agent, env={"KIT_FAKE_PUSHER": "agent"})
        sb.poll()
        line = self.proof_line(sb.fake("agent").get_pr("org/app", number)["body"])
        self.assertIn("skipped", line)
        self.assertIn('feature "prints the report" is new in this PR', line)
        self.assertIn("and the code changed since", line)
        self.assertNotIn("kit-settings has no feature or property by that name", sb.fake("agent").get_pr("org/app", number)["body"])

    def test_a_stale_test_drive_posts_no_summary_so_it_does_not_count(self):
        sb = self.sb
        sb.branch("undriven")
        with open(os.path.join(sb.agent, "kit-settings"), encoding="utf-8") as handle:
            settings = handle.read()
        sb.commit({"kit-settings": settings + ROW, "tests/proofs/report.sh": REPORT}, "Report command")
        sb.kit_run(["test-drive", "--all"], sb.agent, "agent")
        sb.commit({"app/report.txt": "report\n"}, "Report text")
        number = sb.open_pr("Report command")
        sb.poll()
        line = self.proof_line(sb.fake("agent").get_pr("org/app", number)["body"])
        self.assertIn("posted no test-drive evidence", line)


if __name__ == "__main__":
    unittest.main()
