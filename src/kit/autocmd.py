"""Scheduled runs (`kit runner nightly`, `kit runner release-run`, `kit runner maintenance`, `kit runner sweep`) and
`kit stats`."""
import json
import os
import sys
from typing import Callable, Optional

from kit import VERSION, automation, errors, friendly, gitutil, github, host as hostmod, hosts, proofcmd, scheduled
from kit import cli
from kit.cli import command, opt
from kit import runner
from kit.settings import Settings


def each_repo(args, work: Callable[[runner.Workspace, Settings, Optional[str]], None], job_name: str, follow_pin: bool = True,
              skip_reason: Optional[Callable[[runner.Workspace], Optional[str]]] = None) -> int:
    """Run work(ws, settings, runner_user) for each repo, with the kit its main pins when follow_pin (handed over when
    that is another kit, which gets this job's own command line, rebuilt from its parsed args, for that one repo). A repo
    skip_reason gives a reason for is skipped with that line, before its settings are read. One repo that fails is
    reported (friendly.report) and the rest still run; the exit code is 1 when any failed."""
    from kit.commands import host_repos
    host = hostmod.load()
    failed = 0
    for repo in host_repos(args):
        try:
            gh = github.for_role("gatekeeper", host.github())
            ws = runner.Workspace(repo, gh, host)
            ws.fetch()
            code = runner.run_pinned(ws, cli.argv_of(job_name, args, drop=("repo", "all")) + ["--repo", repo]) if follow_pin else None
            if code is not None:
                failed += code != 0
                continue
            print("%s: kit %s" % (repo, VERSION), flush=True)
            reason = skip_reason(ws) if skip_reason else None
            if reason:
                print("%s: %s" % (repo, reason), flush=True)
                continue
            same_user = host.row("runner").get("mode") == "same-user"
            work(ws, ws.settings_at(ws.tip()), None if same_user else host.users().get("runner"))
        except Exception as exc:  # isolate repos: the next one still runs
            if os.environ.get("KIT_DEBUG"):
                raise
            failed += 1
            friendly.report(exc, "%s (%s)" % (" ".join(sys.argv[1:3]) or "runner", repo), sys.argv[1:])
    return 1 if failed else 0


def _print(result) -> None:
    print(result["line"] if isinstance(result, dict) else result)
    details = result.pop("details", None) if isinstance(result, dict) else None
    if details:
        print("\n".join(details))
    print(json.dumps(result, sort_keys=True, default=str))


@command("runner nightly", "Check main after changes or a week since the last clean run",
         "kit runner nightly --repo my-org/my-app", [opt("--repo"), opt("--all", action="store_true"),
          opt("--now", action="store_true", help="run the full suite even when unchanged")], runnable_example=False)
def cmd_nightly(args) -> int:
    return each_repo(args, lambda ws, settings, runner_user: _print(scheduled.nightly(ws, settings, runner_user, args.now)), "runner nightly")


@command("runner release-run", "Scheduled or on request: drive every feature on main like a user; report what fails for fix PRs",
         "kit runner release-run --repo my-org/my-app", [opt("--repo"), opt("--all", action="store_true")], runnable_example=False)
def cmd_release_run(args) -> int:
    return each_repo(args, lambda ws, settings, runner_user: _print(scheduled.release_run(ws, settings, runner_user)), "runner release-run")


@command("runner maintenance", "Scheduled: run each due maintenance bot as the runner user; a change becomes a PR",
         "kit runner maintenance --repo my-org/my-app --bot refresh-data",
         [opt("--repo"), opt("--all", action="store_true"), opt("--bot", help="only this bot"),
          opt("--now", action="store_true", help="run even if it is not due")], runnable_example=False)
def cmd_maintenance(args) -> int:
    def work(ws: runner.Workspace, settings: Settings, runner_user: Optional[str]) -> None:
        results = scheduled.maintenance(ws, settings, runner_user, args.bot, args.now)
        if not results:
            print("%s: no maintenance bot due" % ws.repo)
        for result in results:
            _print(result)
    return each_repo(args, work, "runner maintenance")


@command("runner merge-ready", "Merge eligible PRs using saved passes without starting checks or reviews",
         "kit runner merge-ready --all", [opt("--repo"), opt("--all", action="store_true")], runnable_example=False)
def cmd_merge_ready(args) -> int:
    def work(ws: runner.Workspace, _settings: Settings, _runner_user: Optional[str]) -> None:
        print(json.dumps(runner.merge_ready(ws), sort_keys=True))
    return each_repo(args, work, "runner merge-ready")


@command("runner sweep", "Auto-revert sweep: every commit on main needs a pass certificate; others get a revert PR",
         "kit runner sweep --repo my-org/my-app", [opt("--repo"), opt("--all", action="store_true")], runnable_example=False)
def cmd_runner_sweep(args) -> int:
    """The backstop for commits that reached main without the gate, so it runs with the installed launcher, never with
    a kit main pins: an uncertified commit must not choose the code that judges it, or turn the sweep off by breaking
    its pin. Exit code 1 when any repo fails."""
    def standby(ws: runner.Workspace) -> Optional[str]:
        active = hosts.load(ws.git_dir, env=ws.gh.git_env())[0].get("active")
        return None if active in (None, ws.host.name()) else "standby host; the active host (%s) sweeps" % active

    def work(ws: runner.Workspace, settings: Settings, _runner_user: Optional[str]) -> None:
        actions = runner.sweep(ws, settings)
        print("%s: %s" % (ws.repo, "; ".join(actions) or "every commit has a pass certificate"))
    return each_repo(args, work, "runner sweep", follow_pin=False, skip_reason=standby)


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
