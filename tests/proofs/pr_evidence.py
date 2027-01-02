"""Proof for the feature "kit pr posts evidence": run `kit test-drive` and `kit pr` like the Agent does, against the
file-backed fake GitHub with a bare repo as the Agent's fork, and keep what a user would look at as text in
KIT_EVIDENCE_DIR: both commands' output, the author-evidence comment and PR body as posted, and the evidence ref on the fork."""
import os
import shlex
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import Sandbox, git
from test_automation import ScheduledRunsTest
from test_new_feature_proof import RunnerJudgesTheAuthorsProofTest
from test_proof_safety import PublishEvidenceTest

from kit import cli, commands, github, proofs

GREET = """#!/bin/sh
out=$(python3 app/main.py)
echo "$out" > "$KIT_EVIDENCE_DIR/app-output.log"
printf 'CLI\\n$ python3 app/main.py\\n%s\\n' "$out" > "$KIT_EVIDENCE_DIR/journey.txt"
printf '{"said": "%s"}\\n' "$out" > "$KIT_EVIDENCE_DIR/result.json"
[ "$out" = hello ] || { echo "expected hello"; exit 1; }
"""
TRAJECTORY = """for t in (0, 0.5, 1):
    x, y, z = 2*t, -t, 10 - 4.9*t*t
    print(f"{t:.1f} {x:.3f} {y:.3f} {z:.3f}")
"""
MEASURE = """#!/bin/sh
set -e
python3 app/trajectory.py > "$KIT_EVIDENCE_DIR/observations.txt"
diff - "$KIT_EVIDENCE_DIR/observations.txt" <<'EXPECTED'
0.0 0.000 0.000 10.000
0.5 1.000 -0.500 8.775
1.0 2.000 -1.000 5.100
EXPECTED
cat > "$KIT_EVIDENCE_DIR/journey.txt" <<'RECORD'
claim=Gravity changes height while horizontal speed stays constant.
action=Launch from 10 m with velocity (2,-1,0) m/s and record time and position every 0.5 s.
observed=All three samples matched within 0.001 m. Final position (2,-1,5.1) m.
RECORD
"""
SETTINGS = ('feature "greets the user"  proof="sh tests/proofs/greet.sh"\n'
            'feature "predicts flight"  proof="sh tests/proofs/flight.sh" required=yes\n')
FILES = {"tests/proofs/greet.sh": GREET, "tests/proofs/flight.sh": MEASURE,
         "app/trajectory.py": TRAJECTORY.replace("4.9*t*t", "4.9*t"),
         "docs/GLOSSARY.md": "# Glossary\n\n- **greets the user**: the app says hello.\n- **predicts flight**: samples a 3D path.\n"}


def save(folder: str, name: str, text: str) -> None:
    with open(os.path.join(folder, name), "w", encoding="utf-8") as handle:
        handle.write(text)


def command_log(args, proc) -> str:
    return "$ kit %s\n(exit %d)\n%s%s" % (shlex.join(args), proc.returncode, proc.stdout, proc.stderr)


REVIEWER = """#!/bin/sh
set -e
cat > /dev/null
grep -F 'Runner full check passed (signed) for head ' pr.md > "$0.pending"
if grep -Fq 'No Runner results are available' pr.md; then exit 1; fi
for source in author runner; do
  file="$source/greets-the-user/journey.txt"
  grep -qx 'hello again' "$file"
  echo "$file" >> "$0.pending"
  cat "$file" >> "$0.pending"
  grep -q '^claim=Gravity' "$source/predicts-flight/journey.txt"
  cat "$source/predicts-flight/journey.txt" >> "$0.pending"
  samples="$source/predicts-flight/observations.txt"
  grep -Fxq '0.5 1.000 -0.500 8.775' "$samples"
  echo "$samples" >> "$0.pending"
  cat "$samples" >> "$0.pending"
done
mv "$0.pending" "$0.packet"
printf '{"session_id":"reader","result":"## Implementation review\\\\nRead greetings and positions from both runs\\\\n## Design review\\\\nCLI\\\\nVERDICT: approve"}\\n'
"""


def refresh_results(sb, number):
    """Run kit pr on the polled PR. Only the GitHub API and checkout are local fixtures."""
    agent = sb.fake("agent")
    repo = "org/app"
    current = agent.get_pr(repo, number)
    bot = dict(__typename="Bot", id="bot-id", login="kit-gatekeeper")
    account = dict(type="Bot", node_id=bot["id"], login=bot["login"] + "[bot]")
    reports = [agent.find_comment(repo, number, marker, account["login"]) for marker in (proofs.STATUS_MARKER, proofs.EVIDENCE_MARKER)]
    urls = ["/pull/%d#issuecomment-%d" % (number, report["id"]) for report in reports]
    output = ["GitHub fixture, head %s on base %s" % (current["head_sha"], current["base_sha"])]
    for editor in (bot, dict(__typename="User", login="someone")):
        edits = [dict(editor=actor, editedAt=str(i), diff="report") for i, actor in enumerate((bot, editor))]
        node = dict(userContentEdits=dict(nodes=edits, pageInfo=dict(hasNextPage=False)))
        api = github.RealGitHub(None, "agent")
        replies = []
        for report in reports:
            sb.fake(account["login"] if editor == bot else editor["login"]).edit_comment(report["id"], report["body"])
            replies.extend([dict(user=account, node_id=str(report["id"])), dict(data=dict(node=node))])
        with mock.patch.dict(os.environ, sb.env("agent"), clear=True), mock.patch.object(commands, "repo_root", return_value=sb.agent), \
                mock.patch.object(github, "for_role", return_value=agent), mock.patch.object(api, "_call", side_effect=replies), \
                mock.patch.object(agent, "comment_revisions", api.comment_revisions):
            if cli.main(["pr", "--no-push", "--session", "proof:pr-evidence"]):
                raise AssertionError("kit pr failed to refresh the checked PR")
        body = agent.get_pr(repo, number)["body"]
        if any((url in body) != (editor == bot) for url in urls):
            raise AssertionError("unexpected Runner links after edit by " + editor["login"])
        output.append("$ kit pr --no-push (REST author %s, GraphQL editor %s)" % (account["login"], editor["login"]))
        output.extend(line for line in body.splitlines() if proofs.RUNNER_RESULTS in line)
        output.append("Current Runner links shown: %d" % sum(url in body for url in urls))
    return "\n".join(output)


def main() -> int:
    with tempfile.TemporaryDirectory() as folder:
        save(folder, "reviewer.sh", REVIEWER)
        return drive(os.path.join(folder, "reviewer.sh"))


def drive(reviewer: str) -> int:
    evidence = os.environ.get("KIT_EVIDENCE_DIR") or tempfile.mkdtemp(prefix="pr-evidence-")
    os.makedirs(evidence, exist_ok=True)
    reviewer_row = 'reviewer test run="sh %s" session=json:session_id trusted=no\n' % reviewer
    sb = Sandbox(extra_settings=SETTINGS + reviewer_row, extra_files=FILES)
    try:
        sb.branch("greeting")
        sample_args = ["test-drive", "--feature", "predicts flight"]
        wrong = sb.kit_run(sample_args, sb.agent, "agent", check=False)
        save(evidence, "wrong-trajectory.log", command_log(sample_args, wrong))
        if not wrong.returncode or "7.550" not in wrong.stdout + wrong.stderr:
            print("Expected the original model to fail at half a second")
            return 1
        sb.commit({"app/main.py": "print('hello again')\n", "tests/proofs/greet.sh": "sh tests/run.sh\n",
                   "app/trajectory.py": TRAJECTORY}, "Change greeting and correct falling distance")
        description = "Returning users see a greeting. The app also shows how a ball falls over time."
        pr_args = ["pr", "--summary", "Greet users and correct the trajectory", "--description", description,
                   "--feature", "greets the user", "--feature", "predicts flight",
                   "--technical-details", "The greeting comes from `app/main.py`.", "--session", "proof:pr-evidence"]
        first = sb.kit_run(pr_args, sb.agent, "agent")
        number = int(first.stdout.split("PR #")[1].split()[0])
        before = sb.fake("agent").get_pr("org/app", number)["body"]
        save(evidence, "tests-only.md", before)
        if 'feature "greets the user" has no complete proof record' not in before:
            print("A passing test command alone must leave the feature proof incomplete")
            return 1
        sb.commit({"tests/proofs/greet.sh": GREET.replace("= hello ]", '= "hello again" ]')}, "Capture the CLI greeting")
        for area in ("app", "tests"):
            sb.kit_run(["overview", "confirm", area, "--no-change", "Greeting demo"], sb.agent, "agent")
        sb.commit({}, "Confirm sample overview")
        drive_args = ["test-drive", "--all"]
        drive = sb.kit_run(drive_args, sb.agent, "agent", check=False)
        opened = sb.kit_run(pr_args, sb.agent, "agent", check=False)
        save(evidence, "kit-test-drive.log", command_log(drive_args, drive))
        save(evidence, "kit-pr.log", command_log(pr_args, opened))
        if drive.returncode != 0 or opened.returncode != 0:
            print("kit test-drive or kit pr failed; see kit-test-drive.log and kit-pr.log")
            return 1
        if number != int(opened.stdout.split("PR #")[1].split()[0]):
            print("Expected an update to the existing PR")
            return 1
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
        lines = [line for text in (before, posted) for line in text.splitlines() if "Feature proof with evidence:" in line]
        sb.fake("agent").update_pr("org/app", number, body=proofs.with_runner_results(posted, "No Runner results are available for this revision."))
        poll = sb.poll()
        approved = any(pr["pr"] == number and pr["ok"] and "test: approve" in pr["reviews"] for pr in poll.get("prs", []))
        if not approved or not os.path.isfile(reviewer + ".packet"):
            print("The local reviewer double could not read both journeys from its packet")
            return 1
        with open(reviewer + ".packet", encoding="utf-8") as packet:
            observed = packet.read()
        save(evidence, "review-packet.txt", observed)
        links = refresh_results(sb, number)
        save(evidence, "journey.txt", "CLI\n" + command_log(pr_args, first) + "\n" + lines[0] + "\n" +
             command_log(drive_args, drive) + command_log(pr_args, opened) + "\n" + lines[-1] +
             "\n$ kit runner poll --repo org/app\nReviewer input from the simulated PR:\n" + observed + "\n" + links + "\n")
        fork = PublishEvidenceTest("test_private_fork_snapshot_reaches_only_review_and_never_earns_a_mark")
        access = RunnerJudgesTheAuthorsProofTest("test_runner_posts_the_access_problem_when_the_private_fork_becomes_unavailable")
        nightly = ScheduledRunsTest("test_a_failing_nightly_is_reported")
        for case in (fork, access, nightly):
            case.debug()
        save(evidence, "observations.txt", "Simulated nightly failure\n" + nightly.observations +
             "\n\n" + fork.observations + "\n\n" + access.observations)
        with open(os.path.join(evidence, "panel.png"), "wb") as image:
            image.write(fork.recovered_image)
        problems = []
        if observed.count("0.5 1.000 -0.500 8.775") != 2 or "predicts-flight/observations.txt" not in files:
            problems.append("expected measured positions from the author and Runner in the review packet")
        if observed.count("hello again") != 2:
            problems.append("expected the author and Runner journeys in the review packet")
        if "Feature proof with evidence: applied" not in posted or "journey.txt" not in files:
            problems.append("the recorded CLI run should prove the feature on the updated PR")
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
        elif "0.5 1.000 -0.500 8.775" not in body:
            problems.append("the comment does not show the observed positions")
        elif '{"said": "hello again"}' not in body:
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
