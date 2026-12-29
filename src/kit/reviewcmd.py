"""Release 3 commands: `kit door` (the Owner's yes before an action) and `kit peer-review` (fresh-session review)."""
import shlex
import shutil
import subprocess
from typing import List

from kit import doors, errors, github, gitutil, host as hostmod, preflight, prcmd, review, runas, runner
from kit.cli import command, opt
from kit.settings import load_text

DOOR_DETAILS = """\
The door's row in kit-settings (on the target branch) locks the one command it runs, e.g.
    door  testflight-upload  two-way  run="./scripts/upload.sh --internal"
`kit door <name>` runs exactly that, from the repo root, on a clean working tree whose commit is on the target branch
or is the head of an open PR. Nothing on the command line can change the command.
How a yes works:
  The first run posts a request in the repo's "kit: door requests" issue and exits 3 without running anything.
  The Owner answers there, in a comment from the Owner's own account:
    kit door yes <id>                          one-way: this one run on this commit; two-way: this request for a day
    kit door yes two-way [until YYYY-MM-DD]    every two-way door, for a day or until the date
    kit door yes <door-name> [until ...]       one two-way door, the same way
  (`ask-first` is the old word for two-way and still works.)
  Run `kit door <name>` again: it runs once the yes is there.
One-way doors also need every preflight habit marked: --mark "Habit: applied" (or skipped/waived: reason)."""


def default_branch(root: str, remote: str) -> str:
    """The remote's default branch, asked of the remote itself (not this clone's config, which an agent can edit)."""
    proc = gitutil.run(["ls-remote", "--symref", remote, "HEAD"], cwd=root, check=False)
    for line in proc.stdout.splitlines():
        if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
            return line[len("ref: refs/heads/"):-len("\tHEAD")]
    raise errors.KitError("cannot tell the default branch of %s (git ls-remote --symref %s HEAD failed)" % (remote, remote))


def door_settings(root: str):
    """kit-settings from the upstream target branch: the default branch's kit-settings names the target (never this
    clone's own kit-settings, which the agent can edit)."""
    upstream = prcmd.upstream_remote(root)
    branch = default_branch(root, upstream)
    gitutil.run(["fetch", "-q", upstream, "+refs/heads/%s:refs/remotes/%s/%s" % (branch, upstream, branch)], cwd=root, check=False)
    ref = "%s/%s" % (upstream, branch)
    text = gitutil.show(ref, "kit-settings", cwd=root)
    if text is None:
        raise errors.KitError("%s has no kit-settings; the doors list must be on the target branch" % ref)
    settings = load_text(text)
    targets = settings.targets()
    if targets and targets[0] != branch:
        branch = targets[0]
        gitutil.run(["fetch", "-q", upstream, "+refs/heads/%s:refs/remotes/%s/%s" % (branch, upstream, branch)], cwd=root, check=False)
        ref = "%s/%s" % (upstream, branch)
        text = gitutil.show(ref, "kit-settings", cwd=root)
        if text is None:
            raise errors.KitError("%s has no kit-settings; the doors list must be on the target branch" % ref)
        settings = load_text(text)
    return settings, ref


def where_commit_is(root: str, gh, repo: str, commit: str, ref: str) -> str:
    """Where the commit about to run is: on the target, or the head of an open PR. Anything else is refused."""
    if gitutil.run(["merge-base", "--is-ancestor", commit, ref], cwd=root, check=False).returncode == 0:
        return " (on %s)" % ref
    for pr in gh.list_open_prs(repo):
        if pr.get("head_sha") == commit:
            return " (head of PR #%d)" % pr["number"]
    raise errors.KitError("commit %s is neither on %s nor the head of an open PR; push it and open the PR first, so the "
                          "Owner can see the code the door runs" % (commit[:12], ref))


@command("door", "Run a door's locked command, once the Owner has said yes (asks for it otherwise)",
         "kit door testflight-upload",
         [opt("name", help="the door's name in kit-settings"),
          opt("--mark", action="append", default=[], help="a preflight mark for a one-way request, e.g. \"Plan first: applied\""),
          opt("--message", default="", help="one line for the Owner: why, and what happens")],
         runnable_example=False, details=DOOR_DETAILS)
def cmd_door(args, gh=None) -> int:
    root = gitutil.toplevel()
    settings, ref = door_settings(root)
    rows = doors.door_rows(settings)
    if args.name not in rows:
        raise errors.KitError("no door named %r on %s; the doors list has: %s" % (args.name, ref, ", ".join(sorted(rows)) or "none"))
    row = rows[args.name]
    kind = doors.kind_of(row)
    command_line = doors.command_of(row)
    checklist = ""
    if kind == "one-way":
        habits = preflight.habits_from(gitutil.show(ref, "PREFLIGHT.md", cwd=root))
        checklist, unmarked = doors.checklist(habits, args.mark)
        if unmarked:
            raise errors.KitError("a one-way door needs every preflight habit marked; add --mark for each:\n" + "\n".join(unmarked))
    dirty = gitutil.out(["status", "--porcelain"], cwd=root)
    if dirty:
        raise errors.KitError("the working tree has uncommitted changes; a door runs only committed code. Commit or "
                              "stash them first:\n" + "\n".join(dirty.splitlines()[:10]))
    owner = settings.role_login("owner")
    gh = gh or github.for_role("agent")
    if owner and gh.login == owner:
        raise errors.KitError("this session is signed in as the Owner (%s); doors need the Owner's yes from a different account "
                              "than the agent's" % owner)
    repo = prcmd.detect_repo(root, settings)
    commit = gitutil.rev("HEAD", cwd=root)
    where = where_commit_is(root, gh, repo, commit, ref)
    rid = doors.request_id(repo, args.name, command_line, kind, commit)
    authors = [a for a in (owner, settings.role_login("agent"), gh.login) if a]
    issue = gh.find_issue(repo, doors.ISSUE_TITLE, authors) or gh.open_issue(
        repo, doors.ISSUE_TITLE, "Requests from `kit door`. Owner: answer each with `kit door yes <id>` in a comment of your own.")
    comments = doors.mark_tampered(gh, repo, gh.list_comments(repo, issue))
    ok, why = doors.approval(comments, owner, rid, args.name, kind, markers_from=[gh.login])
    if not ok:
        marker = "<!-- kit:door-request %s -->" % rid
        if not any(marker in c["body"] and c["author"] == gh.login for c in comments):
            gh.add_comment(repo, issue, doors.request_text(rid, args.name, kind, command_line, commit,
                                                           args.message or row.opts.get("msg", ""), checklist, where))
        print("WAITING: door %s (%s) needs the Owner's yes: %s." % (args.name, kind, why))
        print("Request %s is in issue #%d (%s). Nothing ran. Run `kit door %s` again after the yes." % (rid, issue, doors.ISSUE_TITLE, args.name))
        return 3
    if kind == "one-way":
        gh.add_comment(repo, issue, doors.used_text(rid, command_line, commit))
    print("door %s: %s; running %s" % (args.name, why, shlex.join(command_line)), flush=True)
    try:
        return subprocess.run(command_line, cwd=root).returncode
    except OSError as exc:
        raise errors.KitError("door %s: could not start %s (%s)" % (args.name, command_line[0], exc.strerror or exc))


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
    tool_runner, isolated = runner.reviewer_setup(host, ws.gh)
    if args.test:
        row = next((r for r in review.reviewers(settings) if r.name == args.test), None)
        if row is None:
            raise errors.KitError("no reviewer row %r in kit-settings; rows: %s"
                                  % (args.test, ", ".join(r.name for r in review.reviewers(settings)) or "none"))
        folder = runas.shared_dir("kit-review-test-")
        try:
            result = review.test_tool(row, tool_runner, folder)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        review.save_tested(host.state_dir(), row.name, result, row=row)
        print("%s %s: version %s, session id %s" % ("PASS" if result["ok"] else "FAIL", row.name, result["version"] or "?",
                                                   "found" if result["session"] else "missing"))
        for problem in result["problems"]:
            print("  " + problem)
        if result["network"] != "reached":
            print("  network: %s" % ("the tool said it ran the test command and nothing arrived at this host's own address "
                                     "(the internet is not tested)" if result["network"] == "blocked" else "not shown; the tool did not say it ran the test command"))
        if result["ok"] and row.opts.get("trusted") != "yes":
            print("  (advice only until the Owner sets trusted=yes on its row)")
        if result["ok"] and not isolated:
            print("  (advice only: `runner mode=same-user` reviews never count)")
        return 0 if result["ok"] else 1
    pr = ws.gh.get_pr(ws.repo, args.pr)
    base = ws.tip()
    with runner.pr_lock(ws, pr["number"]) as mine:
        if not mine:
            raise errors.KitError("PR #%d is being checked or reviewed by another run on this host; try again when it ends" % args.pr)
        state = ws.load_state()
        record = state["verdicts"].get("%d:%s:%s" % (pr["number"], base, pr["head_sha"]))
        if not record or not record.get("ok"):
            raise errors.KitError("PR #%d has no passing full check on the current %s and head; the runner checks it first" % (args.pr, ws.target))
        if args.again:
            key = runner.review_key(pr, base)
            ws.update_state(lambda fresh: fresh.get("reviews", {}).pop(key, None))
        results = runner.peer_review(ws, pr, record, settings, tool_runner, isolated)
        if results:
            if not runner.current_review_target(ws, pr, base):
                raise errors.KitError("review target or active host changed, so the review was not published")
            runner.publish_review(ws, pr, results)
    print(review.render(results, pr["head_sha"]))
    return 0
