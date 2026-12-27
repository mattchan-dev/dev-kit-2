"""Proof for the feature "kit pr posts evidence": run `kit test-drive` and `kit pr` like the Agent does, against the
file-backed fake GitHub with a bare repo as the Agent's fork, and keep what a user would look at as text in
KIT_EVIDENCE_DIR: both commands' output, the author-evidence comment and PR body as posted, and the evidence ref on the fork."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import Sandbox, git

from kit import proofs

GREET = """#!/bin/sh
out=$(python3 app/main.py)
echo "$out" > "$KIT_EVIDENCE_DIR/app-output.log"
printf '{"said": "%s"}\\n' "$out" > "$KIT_EVIDENCE_DIR/result.json"
[ "$out" = hello ] || { echo "expected hello"; exit 1; }
"""
SETTINGS = 'feature "greets the user"  proof="sh tests/proofs/greet.sh"\n'
FILES = {"tests/proofs/greet.sh": GREET, "docs/GLOSSARY.md": "# Glossary\n\n- **greets the user**: the app says hello.\n"}


def save(folder: str, name: str, text: str) -> None:
    with open(os.path.join(folder, name), "w", encoding="utf-8") as handle:
        handle.write(text)


def command_log(args, proc) -> str:
    return "$ kit %s\n(exit %d)\n%s%s" % (" ".join(args), proc.returncode, proc.stdout, proc.stderr)


def main() -> int:
    evidence = os.environ.get("KIT_EVIDENCE_DIR") or tempfile.mkdtemp(prefix="pr-evidence-")
    os.makedirs(evidence, exist_ok=True)
    sb = Sandbox(extra_settings=SETTINGS, extra_files=FILES)
    try:
        sb.branch("about-page")
        sb.commit({"app/about.txt": "about\n"}, "About page")
        drive_args = ["test-drive", "--all"]
        drive = sb.kit_run(drive_args, sb.agent, "agent", check=False)
        description = "Visitors used to have to ask us what the app does. Now they can read the About page."
        pr_args = ["pr", "--summary", "Add an About page", "--description", description,
                   "--technical-details", "The page reads `app/about.txt`.", "--session", "proof:pr-evidence"]
        opened = sb.kit_run(pr_args, sb.agent, "agent", check=False)
        save(evidence, "kit-test-drive.log", command_log(drive_args, drive))
        save(evidence, "kit-pr.log", command_log(pr_args, opened))
        if drive.returncode != 0 or opened.returncode != 0:
            print("kit test-drive or kit pr failed; see kit-test-drive.log and kit-pr.log")
            return 1
        number = int(opened.stdout.split("PR #")[1].split()[0])
        ref = proofs.evidence_ref(number)
        commit = git(["rev-parse", "--verify", "--quiet", ref], sb.fork, check=False)
        listing = git(["for-each-ref", "refs/kit/evidence"], sb.fork)
        files = git(["ls-tree", "-r", "--name-only", commit], sb.fork) if commit else ""
        save(evidence, "fork-evidence-ref.txt", "$ git for-each-ref refs/kit/evidence (on the fork)\n%s\n\n"
                                                "$ git ls-tree -r --name-only %s\n%s\n" % (listing, ref, files))
        found = sb.fake("agent").find_comment("org/app", number, proofs.AUTHOR_EVIDENCE_MARKER)
        body = found["body"] if found else ""
        shown = body.replace(proofs.AUTHOR_EVIDENCE_MARKER, "[kit:author-evidence marker]")
        save(evidence, "author-evidence-comment.md", shown or "(no kit:author-evidence comment on the PR)\n")
        posted = sb.fake("agent").get_pr("org/app", number)["body"]
        save(evidence, "pr-body.md", posted)
        problems = []
        if "## ELI10\n\n" + description not in posted.split("## Technical details")[0] or "## Technical details" not in posted.split("session:")[0]:
            problems.append("the PR should explain the change before technical details and checks")
        if not commit:
            problems.append("no %s on the fork" % ref)
        if not body:
            problems.append("no kit:author-evidence comment on PR #%d" % number)
        elif "/pull/%d#issuecomment-%d" % (number, found["id"]) not in posted:
            problems.append("the PR does not link the published test output")
        elif commit and "/blob/%s/" % commit not in body:
            problems.append("the comment's links do not point at the evidence commit %s" % commit[:7])
        elif '{"said": "hello"}' not in body:
            problems.append("the comment does not show the proof's JSON output inline")
        for line in problems:
            print(line)
        if not problems:
            print("PR #%d: %s on the fork is %s; one author-evidence comment links it" % (number, ref, commit[:7]))
        return 1 if problems else 0
    finally:
        sb.cleanup()


if __name__ == "__main__":
    sys.exit(main())
