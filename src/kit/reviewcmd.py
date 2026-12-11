"""Release 3 commands: `kit door` (the Owner's yes before an action) and `kit peer-review` (fresh-session review)."""
import argparse
import json
import os
import subprocess
import tempfile
from typing import List

from kit import doors, errors, github, gitutil, host as hostmod, preflight, prcmd, review, runner
from kit.cli import command, opt
from kit.settings import load, load_text

DOOR_DETAILS = """\
How a yes works:
  The first run posts a request in the repo's "kit: door requests" issue and exits 3 without running anything.
  The Owner answers there, in a comment from the Owner's own account:
    kit door yes <id>                          this one request (the only way through a one-way door)
    kit door yes ask-first [until YYYY-MM-DD]  every ask-first door, for a day or until the date
    kit door yes <door-name> [until ...]       one ask-first door, the same way
  Run the same command again: it runs once the yes is there. A one-way yes covers one run on one commit.
  The doors list comes from kit-settings on the target branch, so a branch cannot change it.
One-way doors also need every preflight habit marked: --mark "Habit: applied" (or skipped/waived: reason)."""


def door_settings(root: str):
    upstream = prcmd.upstream_remote(root)
    local = load(os.path.join(root, "kit-settings"))
    target = local.targets()[0]
    gitutil.run(["fetch", "-q", upstream, target], cwd=root, check=False)
    ref = "%s/%s" % (upstream, target)
    text = gitutil.show(ref, "kit-settings", cwd=root)
    if text is None:
        raise errors.KitError("%s has no kit-settings; the doors list must be on the target branch" % ref)
    return load_text(text), ref, local


def split_remainder(words: List[str]):
    """Options written after the door's name (before `--`), and the command after `--`."""
    if "--" in words:
        cut = words.index("--")
        return words[:cut], words[cut + 1:]
    return [], list(words)


@command("door", "Run an action on the doors list, once the Owner has said yes (asks for it otherwise)",
         "kit door testflight-upload -- ./scripts/upload.sh",
         [opt("name", help="the door's name in kit-settings"),
          opt("--mark", action="append", default=[], help="a preflight mark for a one-way request, e.g. \"Plan first: applied\""),
          opt("--message", default="", help="one line for the Owner: why, and what happens"),
          opt("cmd", nargs=argparse.REMAINDER, help="the command to run, after --")],
         runnable_example=False, details=DOOR_DETAILS)
def cmd_door(args, gh=None) -> int:
    root = gitutil.toplevel()
    settings, ref, local = door_settings(root)
    rows = doors.door_rows(settings)
    if args.name not in rows:
        raise errors.KitError("no door named %r on %s; the doors list has: %s" % (args.name, ref, ", ".join(sorted(rows)) or "none"))
    before, command_line = split_remainder(args.cmd)
    if before:
        extra = argparse.ArgumentParser(prog="kit door")
        extra.add_argument("--mark", action="append", default=[])
        extra.add_argument("--message", default="")
        more = extra.parse_args(before)
        args.mark += more.mark
        args.message = more.message or args.message
    if not command_line:
        raise errors.KitError("give the command after --, e.g. `kit door %s -- ./deploy.sh`" % args.name)
    row = rows[args.name]
    kind = doors.kind_of(row)
    owner = settings.role_login("owner")
    gh = gh or github.for_role("agent")
    if owner and gh.login == owner:
        raise errors.KitError("this session is signed in as the Owner (%s); doors need the Owner's yes from a different account "
                              "than the agent's" % owner)
    repo = prcmd.detect_repo(root, local)
    commit = gitutil.rev("HEAD", cwd=root)
    rid = doors.request_id(repo, args.name, command_line, kind, commit)
    issue = gh.find_issue(repo, doors.ISSUE_TITLE) or gh.open_issue(
        repo, doors.ISSUE_TITLE, "Requests from `kit door`. Owner: answer each with `kit door yes <id>` in a comment of your own.")
    comments = gh.list_comments(repo, issue)
    ok, why = doors.approval(comments, owner, rid, args.name, kind)
    if not ok:
        checklist = ""
        if kind == "one-way":
            habits = preflight.habits_from(gitutil.show(ref, "PREFLIGHT.md", cwd=root))
            checklist, unmarked = doors.checklist(habits, args.mark)
            if unmarked:
                raise errors.KitError("a one-way door needs every preflight habit marked; add --mark for each:\n" + "\n".join(unmarked))
        marker = "<!-- kit:door-request %s -->" % rid
        if not any(marker in c["body"] for c in comments):
            gh.add_comment(repo, issue, doors.request_text(rid, args.name, kind, command_line, commit,
                                                           args.message or row.opts.get("msg", ""), checklist))
        print("WAITING: door %s (%s) needs the Owner's yes: %s." % (args.name, kind, why))
        print("Request %s is in issue #%d (%s). Nothing ran. Run the same command again after the yes." % (rid, issue, doors.ISSUE_TITLE))
        return 3
    if kind == "one-way":
        gh.add_comment(repo, issue, "kit door used %s\n\nRan `%s` at commit `%s`." % (rid, " ".join(command_line), commit[:12]))
    print("door %s: %s; running it" % (args.name, why), flush=True)
    return subprocess.run(command_line, cwd=os.getcwd()).returncode


REVIEW_DETAILS = """\
Runs on the Runner host as the gatekeeper user. The runner also starts reviews by itself after a PR passes its full
check; this command is for a first test of a tool and for a re-run.
  kit peer-review --test claude    run the tool once as the reviewer user: it must answer, show a session id, and meet
                                   min-version. A pass is recorded on this host; a row counts only with trusted=yes too.
  kit peer-review --pr 12          review PR #12 now (it must have a passing full check on the current target)."""


def _workspace(args):
    host = hostmod.load()
    repos = [args.repo] if args.repo else [r.name for r in host.repos()]
    if not repos:
        raise errors.KitError("no repo: pass --repo <org>/<name> or add a repo row to the host config")
    gh = github.for_role("gatekeeper", host.github())
    ws = runner.Workspace(repos[0], gh, host)
    ws.fetch()
    return host, ws


def tool_runner_for(host):
    same_user = host.row("runner").get("mode") == "same-user"
    return review.host_runner(None if same_user else host.users().get("reviewer"))


@command("peer-review", "Gatekeeper: have a fresh session of a reviewer tool review a PR, or test a reviewer tool",
         "kit peer-review --test claude",
         [opt("--test", metavar="TOOL", help="test this reviewer row on this host"), opt("--pr", type=int, help="review this PR now"),
          opt("--again", action="store_true", help="with --pr: review again even if this head has reviews"), opt("--repo")],
         runnable_example=False, details=REVIEW_DETAILS)
def cmd_peer_review(args) -> int:
    if bool(args.test) == bool(args.pr):
        raise errors.KitError("give exactly one of --test TOOL or --pr N")
    host, ws = _workspace(args)
    settings = ws.settings_at(ws.tip())
    if args.test:
        row = next((r for r in review.reviewers(settings) if r.name == args.test), None)
        if row is None:
            raise errors.KitError("no reviewer row %r in kit-settings; rows: %s"
                                  % (args.test, ", ".join(r.name for r in review.reviewers(settings)) or "none"))
        folder = tempfile.mkdtemp(prefix="kit-review-test-")
        os.chmod(folder, 0o755)
        result = review.test_tool(row, tool_runner_for(host), folder)
        os.rmdir(folder)
        review.save_tested(host.state_dir(), row.name, result)
        print("%s %s: version %s, session id %s" % ("PASS" if result["ok"] else "FAIL", row.name, result["version"] or "?",
                                                   "found" if result["session"] else "missing"))
        for problem in result["problems"]:
            print("  " + problem)
        if result["ok"] and row.opts.get("trusted") != "yes":
            print("  (advice only until the Owner sets trusted=yes on its row)")
        return 0 if result["ok"] else 1
    pr = ws.gh.get_pr(ws.repo, args.pr)
    base = ws.tip()
    state = ws.load_state()
    record = state["verdicts"].get("%d:%s:%s" % (pr["number"], base, pr["head_sha"]))
    if not record or not record.get("ok"):
        raise errors.KitError("PR #%d has no passing full check on the current %s and head; the runner checks it first" % (args.pr, ws.target))
    if args.again:
        state.get("reviews", {}).pop(runner.review_key(pr), None)
        ws.save_state(state)
    results = runner.peer_review(ws, pr, record, settings, tool_runner_for(host))
    print(review.render(results, pr["head_sha"]))
    return 0
