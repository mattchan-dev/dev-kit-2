"""Release 4 commands: scheduled runs (`kit runner nightly`, `kit runner release-run`, `kit runner maintenance`) and
`kit stats`."""
import json
from typing import Optional

from kit import automation, errors, gitutil, github, host as hostmod, proofcmd, scheduled
from kit.cli import command, opt
from kit.runner import Workspace


def _each_repo(args):
    from kit.commands import host_repos
    host = hostmod.load()
    for repo in host_repos(args):
        gh = github.for_role("gatekeeper", host.github())
        ws = Workspace(repo, gh, host)
        ws.fetch()
        same_user = host.row("runner").get("mode") == "same-user"
        yield ws, ws.settings_at(ws.tip()), None if same_user else host.users().get("runner")


def _print(result) -> None:
    print(result["line"] if isinstance(result, dict) else result)
    print(json.dumps(result, sort_keys=True, default=str))


@command("runner nightly", "Scheduled: full check and test-drive on main, rules over every file; reports failures, PRs the flaky list",
         "kit runner nightly --repo my-org/my-app", [opt("--repo"), opt("--all", action="store_true")], runnable_example=False)
def cmd_nightly(args) -> int:
    for ws, settings, runner_user in _each_repo(args):
        _print(scheduled.nightly(ws, settings, runner_user))
    return 0


@command("runner release-run", "Scheduled or on request: drive every feature on main like a user; report what fails for fix PRs",
         "kit runner release-run --repo my-org/my-app", [opt("--repo"), opt("--all", action="store_true")], runnable_example=False)
def cmd_release_run(args) -> int:
    for ws, settings, runner_user in _each_repo(args):
        _print(scheduled.release_run(ws, settings, runner_user))
    return 0


@command("runner maintenance", "Scheduled: run each due maintenance bot as the runner user; a change becomes a PR",
         "kit runner maintenance --repo my-org/my-app --bot refresh-data",
         [opt("--repo"), opt("--all", action="store_true"), opt("--bot", help="only this bot"),
          opt("--now", action="store_true", help="run even if it is not due")], runnable_example=False)
def cmd_maintenance(args) -> int:
    for ws, settings, runner_user in _each_repo(args):
        results = scheduled.maintenance(ws, settings, runner_user, args.bot, args.now)
        if not results:
            print("%s: no maintenance bot due" % ws.repo)
        for result in results:
            _print(result)
    return 0


@command("stats", "Merges, reverts, time per PR, full-check speed and the auto-merge conditions (from refs/kit/status)",
         "kit stats", [opt("--json", action="store_true")], runnable_example=False)
def cmd_stats(args) -> int:
    status = proofcmd.published_status(gitutil.toplevel())
    if not status:
        raise errors.KitError("no published status yet (refs/kit/status); the Runner writes it on every poll")
    data = {"stats": status.get("stats", {}), "auto_merge": status.get("auto_merge")}
    if args.json:
        print(json.dumps(data, indent=1, sort_keys=True))
        return 0
    for key, value in sorted(data["stats"].items()):
        print("%-20s %s" % (key, "-" if value is None else value))
    if data["auto_merge"]:
        print("\n" + "\n".join(automation.render_auto_merge(data["auto_merge"])))
    return 0
