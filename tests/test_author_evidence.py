"""`kit pr` posts the author's feature proof on the PR (docs/plans/kit-pr-posts-evidence.md): after a fresh
`kit test-drive` it pushes refs/kit/evidence/pr-<n> to the fork and keeps one kit:author-evidence comment; a stale
test-drive pushes nothing and says so; unsafe files never reach the ref; a failed push still opens the PR."""
import os
import unittest

from harness import SandboxTest, git

from kit import proofs

TOKEN = "ghp_" + "a" * 36
GREET = """#!/bin/sh
out=$(python3 app/main.py)
echo "$out" > "$KIT_EVIDENCE_DIR/output.log"
printf 'CLI\\n$ python3 app/main.py\\n%s\\n' "$out" > "$KIT_EVIDENCE_DIR/journey.txt"
printf '\\211PNG\\r\\n\\032\\nfake' > "$KIT_EVIDENCE_DIR/screen.png"
[ "$out" = hello ] || { echo "expected hello"; exit 1; }
"""
REPORT = """#!/bin/sh
i=1
while [ $i -le 25 ]; do echo "report line $i" >> "$KIT_EVIDENCE_DIR/run.log"; i=$((i+1)); done
echo "token ghp_$(printf 'a%.0s' $(seq 36))" >> "$KIT_EVIDENCE_DIR/run.log"
echo '{"status": "ok", "rows": 3}' > "$KIT_EVIDENCE_DIR/result.json"
printf 'CLI\\n$ cat result.json\\n' > "$KIT_EVIDENCE_DIR/journey.txt"
cat "$KIT_EVIDENCE_DIR/result.json" >> "$KIT_EVIDENCE_DIR/journey.txt"
echo "SECRET=hunter2hunter2" > "$KIT_EVIDENCE_DIR/.env"
ln -s "$PWD/kit-settings" "$KIT_EVIDENCE_DIR/link.log"
"""
GLOSSARY = "# Glossary\n\n- **greets the user**: the app says hello.\n- **prints the report**: the report command prints rows.\n"
FEATURES = ('feature "greets the user"  proof="sh tests/proofs/greet.sh"\n'
            'feature "prints the report"  proof="sh tests/proofs/report.sh"\n')
FILES = {"tests/proofs/greet.sh": GREET, "tests/proofs/report.sh": REPORT, "docs/GLOSSARY.md": GLOSSARY}
MARKER = proofs.AUTHOR_EVIDENCE_MARKER


class AuthorEvidenceTest(SandboxTest):
    extra_settings = FEATURES
    extra_files = FILES

    def drive_and_open(self, branch: str) -> int:
        sb = self.sb
        sb.branch(branch)
        sb.commit({"app/about.txt": "about\n"}, "About page")
        sb.kit_run(["test-drive", "--all"], sb.agent, "agent")
        return sb.open_pr("About page")

    def fork_ref(self, number: int) -> str:
        return git(["rev-parse", "--verify", "--quiet", proofs.evidence_ref(number)], self.sb.fork, check=False)

    def author_comments(self, number: int):
        return [c for c in self.sb.fake("x").list_comments("org/app", number) if MARKER in c["body"]]

    def test_fresh_test_drive_pushes_the_ref_to_the_fork_and_posts_one_comment_linking_it(self):
        sb = self.sb
        number = self.drive_and_open("fresh")
        commit = self.fork_ref(number)
        self.assertTrue(commit, "the evidence ref is on the fork")
        self.assertEqual(git(["log", "-1", "--format=%an", commit], sb.fork), "kit-agent")
        self.assertFalse(git(["rev-parse", "--verify", "--quiet", proofs.evidence_ref(number)], sb.base, check=False),
                         "nothing is pushed to the project's own repo")
        comments = self.author_comments(number)
        self.assertEqual(len(comments), 1)
        body = comments[0]["body"]
        self.assertEqual(comments[0]["author"], "agent")
        self.assertIn("Agent's `kit test-drive` on", body)
        self.assertIn("![screen.png](https://github.com/agent/app/blob/%s/greets-the-user/screen.png?raw=true)" % commit, body)
        self.assertIn("`sh tests/proofs/report.sh`", body)
        self.assertIn("[run.log](https://github.com/agent/app/blob/%s/prints-the-report/run.log?raw=true) (last 20 of 26 lines)" % commit, body)
        self.assertIn("report line 25", body)
        self.assertNotIn("report line 5\n", body)
        self.assertIn('{"status": "ok", "rows": 3}', body)
        pr_body = sb.fake("agent").get_pr("org/app", number)["body"]
        self.assertIn("[View the author's test output and files](https://github.com/org/app/pull/%d#issuecomment-%d)" %
                      (number, comments[0]["id"]), pr_body)
        self.assertIn("evidence [%s](https://github.com/agent/app/tree/%s)" % (commit[:7], commit), pr_body)

    def test_publication_rechecks_the_files_from_the_preview(self):
        sb = self.sb
        sb.branch("lost")
        sb.commit({"app/about.txt": "about\n"}, "About page")
        sb.kit_run(["test-drive", "--all"], sb.agent, "agent")
        os.unlink(os.path.join(sb.agent, proofs.EVIDENCE_DIR, "greets-the-user", "journey.txt"))
        number = sb.open_pr("About page")
        body = sb.fake("agent").get_pr("org/app", number)["body"]
        self.assertIn('feature "greets the user" has no complete proof record', body)
        summary = proofs.read_author_summary(self.author_comments(number)[0]["body"])
        self.assertEqual([r["journey"] for r in summary["results"]], ["", "CLI"])

    def test_adding_and_replacing_valid_journeys_after_the_run_earns_no_credit(self):
        sb = self.sb
        sb.branch("swapped")
        sb.commit({"tests/proofs/report.sh": "true\n"}, "No report")
        sb.kit_run(["test-drive", "--all"], sb.agent, "agent")
        for folder in ("greets-the-user", "prints-the-report"):
            with open(os.path.join(sb.agent, proofs.EVIDENCE_DIR, folder, "journey.txt"), "w") as handle:
                handle.write("CLI\n$ other\nunrelated output\n")
        number = sb.open_pr("Swapped files")
        body = sb.fake("agent").get_pr("org/app", number)["body"]
        self.assertIn("Feature proof with evidence: skipped", body)
        summary = proofs.read_author_summary(self.author_comments(number)[0]["body"])
        self.assertEqual([r["journey"] for r in summary["results"]], ["", ""])

    def test_unsafe_files_never_reach_the_ref_and_a_token_in_a_log_is_scrubbed(self):
        sb = self.sb
        number = self.drive_and_open("safe")
        commit = self.fork_ref(number)
        published = git(["ls-tree", "-r", "--name-only", commit], sb.fork).split()
        self.assertIn("prints-the-report/run.log", published)
        self.assertNotIn("prints-the-report/.env", published)
        self.assertNotIn("prints-the-report/link.log", published)
        self.assertNotIn(TOKEN, git(["show", "%s:prints-the-report/run.log" % commit], sb.fork))
        self.assertNotIn(TOKEN, self.author_comments(number)[0]["body"])

    def test_a_second_kit_pr_updates_the_same_comment(self):
        sb = self.sb
        number = self.drive_and_open("again")
        first = self.author_comments(number)[0]["id"]
        out = sb.kit_run(["pr", "--session", "test:session-1"], sb.agent, "agent").stdout
        self.assertIn("evidence: pushed %s" % proofs.evidence_ref(number), out)
        comments = self.author_comments(number)
        self.assertEqual([c["id"] for c in comments], [first])
        pr_body = sb.fake("agent").get_pr("org/app", number)["body"]
        self.assertEqual(pr_body.count("evidence ["), 1)
        self.assertIn("evidence [%s]" % self.fork_ref(number)[:7], pr_body)

    def test_a_code_change_without_a_new_test_drive_pushes_nothing_and_the_comment_says_stale(self):
        sb = self.sb
        number = self.drive_and_open("stale")
        before = self.fork_ref(number)
        sb.commit({"app/main.py": "print('hello')\nprint('more')\n"}, "More output")
        out = sb.kit_run(["pr", "--session", "test:session-1"], sb.agent, "agent").stdout
        self.assertIn("stale, nothing published", out)
        self.assertEqual(self.fork_ref(number), before)
        body = self.author_comments(number)[0]["body"]
        self.assertIn("Stale:", body)
        self.assertNotIn("screen.png", body)
        self.assertNotIn("evidence [", sb.fake("agent").get_pr("org/app", number)["body"])

    def test_a_failed_push_still_opens_the_pr_and_says_the_evidence_was_not_published(self):
        sb = self.sb
        hook = os.path.join(sb.fork, "hooks", "pre-receive")
        with open(hook, "w") as handle:
            handle.write('#!/bin/sh\nwhile read old new ref; do case "$ref" in refs/kit/*) echo "refs/kit is closed" >&2; exit 1;; esac; done\n')
        os.chmod(hook, 0o755)
        number = self.drive_and_open("nopush")
        self.assertFalse(self.fork_ref(number))
        self.assertEqual(self.author_comments(number), [])
        body = sb.fake("agent").get_pr("org/app", number)["body"]
        self.assertIn("Evidence not published:", body)
        self.assertNotIn("View the author's test output", body)
        self.assertNotIn('feature "greets the user": works', body)
        self.assertIn("`kit pr` still opened the PR", body)

    def test_test_drive_empties_each_proof_folder_and_only_named_proof_folders_are_published(self):
        sb = self.sb
        sb.branch("leftovers")
        sb.commit({"app/about.txt": "about\n"}, "About page")
        evidence = os.path.join(sb.agent, proofs.EVIDENCE_DIR)
        sb.write(evidence, "greets-the-user/old-run.png", "old")
        sb.write(evidence, "removed-proof/old.log", "old")
        sb.kit_run(["test-drive", "--all"], sb.agent, "agent")
        self.assertFalse(os.path.exists(os.path.join(evidence, "greets-the-user", "old-run.png")))
        number = sb.open_pr("About page")
        published = git(["ls-tree", "-r", "--name-only", self.fork_ref(number)], sb.fork).split()
        self.assertFalse([p for p in published if p.startswith("removed-proof/") or p.endswith("old-run.png")])


class RenderTextEvidenceTest(unittest.TestCase):
    def test_runner_links_start_in_markdown_outside_the_html_comment(self):
        link = "[Full check results](https://example.org/log)"
        body = proofs.with_runner_results("\n".join(proofs.body_section(None, False)), link)
        self.assertIn("\n\n" + link, body)
        self.assertEqual(body.count(link), 1)

    def test_refreshing_links_keeps_the_description_and_author_output(self):
        for original in ("Summary\n\n## Preflight\n", "Summary\n\n## Testing and evidence\n\nAuthor output\n"):
            first = proofs.with_runner_results(original, "Old check")
            updated = proofs.with_runner_results(first, "New check")
            self.assertEqual(updated.count(proofs.TESTING_HEADING), 1)
            self.assertNotIn("Old check", updated)
            self.assertEqual(updated, proofs.with_runner_results(updated, "New check"))
            self.assertIn(original.strip().splitlines()[-1], updated)
            self.assertTrue(updated.startswith("Summary"))

    def render(self, text):
        files = [{"path": "f/out.log", "size": len(text)}]
        results = [{"feature": "f", "ok": True, "required": False, "evidence_dir": "f", "command": "kit report"}]
        return proofs.render_evidence(results, files, lambda p: "URL/" + p, lambda p: text, "<!-- m -->", "who")

    def test_a_short_log_shows_whole_and_a_long_one_shows_its_last_lines(self):
        self.assertIn("(full file):\n```\none\ntwo\n```", self.render("one\ntwo\n"))
        long_text = "".join("line %d\n" % i for i in range(1, 31))
        shown = self.render(long_text)
        self.assertIn("(last 20 of 30 lines)", shown)
        self.assertIn("line 30", shown)
        self.assertNotIn("line 10\n", shown)

    def test_backticks_in_the_text_cannot_close_the_block_early(self):
        shown = self.render("before\n```\nafter\n")
        self.assertIn("````\nbefore\n```\nafter\n````", shown)


if __name__ == "__main__":
    unittest.main()
