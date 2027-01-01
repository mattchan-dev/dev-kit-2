"""Scheduled runs (release 4), started by the Runner host's clock as the gatekeeper user. Each opens a PR or posts a
report (an issue); none merges anything. Output is scrubbed; a quiet run is one line (the nightly adds its report).

- `kit runner nightly`: full check and test-drive on the target's tip, the rules over every file, required docs present.
  A failure is reported to the Owner (issue). Its output is its one-line result, then the hotspots report
  (`kit report hotspots`); a report that cannot be made says why in one line and never stops the run. The machine numbers that belong on main (the flaky list in
  docs/STATUS.md) arrive as a PR from the Gatekeeper.
- `kit runner release-run`: every feature proof and the verify driver on the tip, like a user going through the whole
  app; the report lists what fails with the reproduce commands, for agents to pick up as fix PRs.
- `kit runner maintenance`: each due `maintenance <name> run="..." every=daily` row runs as the runner user on a copy
  of the tip, for at most timeout= seconds (default 3600; past it the bot's whole process group is stopped and the run
  is reported); if it changed files, the Gatekeeper opens a PR with exactly that change.
"""
from datetime import date
import os
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple

from kit import automation, checkcache, checks, errors, gitutil, lessons, prcmd, preflight, proofs, review, runas, secretguard, sweep
from kit.runner import Candidate, Workspace, flaky_report, job_lock, make_bundle, reviewer_setup, run_level_as_runner
from kit.settings import Row, Settings

ISSUE_NIGHTLY = "kit nightly: %s failed on %s"
ISSUE_RELEASE = "kit release run %s: %s"
BOT_TIMEOUT_S = 3600


def today() -> str:
    return os.environ.get("KIT_TODAY") or time.strftime("%Y-%m-%d")


def tip_candidate(ws: Workspace) -> Candidate:
    tip = ws.tip()
    return Candidate(tip, tip, tip, gitutil.out(["rev-parse", tip + "^{tree}"], cwd=ws.git_dir), [])


def gatekeeper_pr(ws: Workspace, branch: str, title: str, summary: str, files: Dict[str, str]) -> Optional[int]:
    """Commit files on a branch off the tip, push it to the repo and open a PR. None when nothing changed."""
    tip = ws.tip()
    with ws.worktree("bot-" + branch.replace("/", "-"), tip) as wt:
        for path, text in files.items():
            full = os.path.join(wt, path)
            os.makedirs(os.path.dirname(full) or wt, exist_ok=True)
            with open(full, "w", encoding="utf-8") as handle:
                handle.write(text)
        return commit_and_open(ws, wt, branch, title, summary)


def commit_and_open(ws: Workspace, wt: str, branch: str, title: str, summary: str) -> Optional[int]:
    gitutil.run(["add", "-A"], cwd=wt)
    if gitutil.run(["diff", "--cached", "--quiet"], cwd=wt, check=False).returncode == 0:
        return None
    found = secretguard.scan_staged(wt, {})
    if found:
        raise errors.KitError("the bot's change holds a secret; nothing pushed:\n" + secretguard.report(found))
    gitutil.run(["commit", "-q", "-m", title], cwd=wt)
    gitutil.run(["push", "-q", "-f", "origin", "HEAD:refs/heads/%s" % branch], cwd=wt, env=ws.gh.git_env())
    habits = preflight.habits_from(ws.show(ws.tip(), "PREFLIGHT.md"))
    decided = preflight.kit_made(habits, "scheduled run by the Gatekeeper; the Owner reviews it")
    body = prcmd.DESCRIPTION + "\n\n%s\n\nOpened by a scheduled run. It merges only through the normal gate.\n\n%s\n\n%s\n" % (
        summary, prcmd.session_line(generated_in=wt), preflight.template(habits, decided))
    return prcmd.open_or_update(ws.gh, ws.repo, branch, ws.target, secretguard.scrub(title), secretguard.scrub(body), habits)[0]


def report(ws: Workspace, title: str, body: str) -> int:
    """Add to the open issue with this title, or open one. Only an issue the Owner, the Agent or the Gatekeeper opened
    counts: on a public repo an outsider could open one first and swallow the reports."""
    from kit.runner import allowed_authors
    existing = ws.gh.find_issue(ws.repo, title, allowed_authors(ws.settings_at(ws.tip()), ws.gh))
    if existing:
        ws.gh.add_comment(ws.repo, existing, secretguard.scrub(body))
        return existing
    return ws.gh.open_issue(ws.repo, title, secretguard.scrub(body))


def nightly_inputs(tip: str, settings: Settings, runner_user: Optional[str]) -> str:
    """Use the local check's tool detection, never its pass records."""
    if any(not checkcache.cacheable(row) for row in settings.of("check")):
        return ""
    runner = runas.for_host(runner_user)
    commands = [row.opts.get(key, "") for row in settings.rows if row.kind in ("check", "verify") + proofs.PROOF_KINDS
                for key in ("run", "proof", "driver")]
    suite = Row("check", [runner.name], {"run": "git " + " ".join(commands)}, 0, "nightly")
    return checkcache.key(tip, suite, runner.env())


def nightly_due(previous: Dict[str, Any], inputs: str, day: int) -> bool:
    last = previous.get("day")
    return not inputs or previous.get("inputs") != inputs or not isinstance(last, int) or not 0 <= day - last < 7


def nightly(ws: Workspace, settings: Settings, runner_user: Optional[str], force: bool = False) -> Dict[str, Any]:
    with job_lock(ws, "nightly") as acquired:
        if not acquired:
            raise errors.KitError("nightly already running for %s. Retry after it finishes." % ws.repo)
        return _nightly(ws, settings, runner_user, force)


def _nightly(ws: Workspace, settings: Settings, runner_user: Optional[str], force: bool) -> Dict[str, Any]:
    candidate = tip_candidate(ws)
    out: Dict[str, Any] = {"run": "nightly", "tip": candidate.commit, "pr": None, "report": None}
    day = date.fromisoformat(today()).toordinal()
    inputs = nightly_inputs(candidate.commit, settings, runner_user)
    if not force and not nightly_due(ws.load_state().get("nightly_pass", {}), inputs, day):
        guide = guide_suggestions(ws, settings)
        line = "nightly %s: skipped unchanged suite, passed within seven days" % candidate.commit[:10]
        return dict(out, skipped=True, guide_line=guide, line=line + ("; " + guide if guide else ""))
    ws.update_state(lambda state: state.pop("nightly_pass", None))
    with ws.worktree("nightly", candidate.commit) as wt:
        results, proof_results, _ = run_level_as_runner(ws, wt, candidate, settings, runner_user, "nightly %s" % ws.repo, None, "nightly")
        missing = [p for p in checks.REQUIRED_DOCS if not os.path.exists(os.path.join(wt, p))]
        status_text = open(os.path.join(wt, "docs/STATUS.md"), encoding="utf-8").read() if "docs/STATUS.md" not in missing else ""
        hotspots_line, out["details"] = hotspots_report(wt, settings)
    ws.record_proofs({"proofs": proof_results, "pr": None, "commit": candidate.commit})
    failed = [r for r in results if not r.ok and not r.advisory]
    out["ok"] = not failed and not missing
    if not out["ok"]:
        lines = ["The nightly run on `%s` failed." % candidate.commit[:12], ""]
        lines += ["- missing required file: %s" % p for p in missing]
        for r in failed:
            failures = proofs.failed_required(proof_results, runner_side=True) if r.name == "proofs" else []
            excerpt = proofs.verdict_lines(failures) if failures else r.lines
            lines.append("- **%s**: %s" % (r.name, " / ".join(excerpt[:5])))
        lines += ["", "Add a backlog ticket for the fix (`kit backlog add`)."]
        out["report"] = report(ws, ISSUE_NIGHTLY % (today(), ws.target), "\n".join(lines))
    history = ws.proof_history()
    if status_text:
        wanted = automation.replace_section(status_text, "Flaky checks", automation.flaky_lines(flaky_report(settings, history)))
        if wanted != status_text:
            out["pr"] = gatekeeper_pr(ws, "kit/nightly-numbers", "Nightly: flaky list in STATUS",
                                      "Updates the list of checks that sometimes fail and then pass on retry. "
                                      "Use it to spot unreliable tests when investigating a failure.\n\n"
                                      "Only `docs/STATUS.md` changes, using nightly results for `%s`." % candidate.commit[:12], {"docs/STATUS.md": wanted})
    out["guide_line"] = guide_suggestions(ws, settings)
    out["line"] = "nightly %s: %s%s; %s" % (candidate.commit[:10], "ok" if out["ok"] else "FAILED (issue #%s)" % out["report"],
                                            ", PR #%s" % out["pr"] if out["pr"] else "", hotspots_line)
    if out["guide_line"]:
        out["line"] += "; " + out["guide_line"]
    if inputs and out["ok"] and all(r.ok for r in results) and all(p.get("ok") for p in proof_results):
        ws.update_state(lambda state: state.update(nightly_pass={"inputs": inputs, "day": day}))
    return out


def guide_suggestions(ws: Workspace, settings: Settings) -> str:
    """The review guide suggestions pass (kit.lessons); a failure says why in one line and never stops the run."""
    if settings.first("option", "review-guide") is None:
        return ""
    try:
        tool_runner, _ = reviewer_setup(ws.host, ws.gh)
        return lessons.suggest(ws, settings, tool_runner, gatekeeper_pr)
    except Exception as exc:
        return "guide suggestions: could not run (%s: %s)" % (type(exc).__name__, str(exc)[:200])


def hotspots_report(root: str, settings: Settings) -> Tuple[str, List[str]]:
    """(summary line, report lines), or one line saying why the report could not be made and no lines."""
    try:
        report = sweep.find(root, settings)
    except Exception as exc:
        return "hotspots: the report could not be made (%s: %s)" % (type(exc).__name__, str(exc)[:200]), []
    return sweep.summary(report), sweep.render(report)


def release_run(ws: Workspace, settings: Settings, runner_user: Optional[str]) -> Dict[str, Any]:
    candidate = tip_candidate(ws)
    every = [p.name for p in proofs.all_proofs(settings)]
    if not every:
        return {"run": "release-run", "line": "release run: no feature rows in kit-settings; nothing to drive", "report": None}
    with ws.worktree("release-run", candidate.commit) as wt:
        results, proof_results, _ = run_level_as_runner(ws, wt, candidate, settings, runner_user, "release run %s" % ws.repo, None, "release-run")
    ws.record_proofs({"proofs": proof_results, "pr": None, "commit": candidate.commit})
    broken = [p for p in proof_results if not p.get("ok") and not p.get("skipped")]
    lines = ["Release run on `%s`: every feature driven like a user. %d of %d work." % (candidate.commit[:12], len(every) - len(broken), len(every)), ""]
    for p in proof_results:
        state = "skipped (%s)" % p.get("why", "") if p.get("skipped") else ("works" if p.get("ok") else "**FAILS**")
        lines.append("- %s: %s" % (p["feature"], state))
        if not p.get("ok") and not p.get("skipped"):
            lines.append("  reproduce: `kit test-drive --feature '%s'%s`" % (p["feature"], " --seed %s" % p["seed"] if p.get("seed") is not None else ""))
    if broken:
        lines += ["", "Agents: take one failure each, fix it in its own PR (`kit pr`), and link this issue."]
    number = report(ws, ISSUE_RELEASE % (today(), candidate.commit[:10]), "\n".join(lines))
    return {"run": "release-run", "report": number, "broken": [p["feature"] for p in broken],
            "line": "release run %s: %d of %d features work (issue #%d)" % (candidate.commit[:10], len(every) - len(broken), len(every), number)}


def maintenance(ws: Workspace, settings: Settings, runner_user: Optional[str], only: Optional[str] = None,
                force: bool = False) -> List[Dict[str, Any]]:
    out = []
    state = ws.load_state()
    for row in settings.of("maintenance"):
        if only and row.name != only:
            continue
        if not row.opts.get("run"):
            out.append({"bot": row.name, "line": "%s: no run= on its row; skipped" % row.name})
            continue
        if not force and not automation.due(state, row.name, row.opts.get("every", "daily")):
            continue
        try:
            out.append(run_bot(ws, row, runner_user))
        except (errors.KitError, subprocess.SubprocessError, OSError) as exc:  # one broken bot never stops the others
            out.append(bot_failed(ws, row, "", str(exc)))
        name = row.name
        ws.update_state(lambda fresh: fresh.setdefault("bots", {}).__setitem__(name, time.time()))
    return out


def bot_failed(ws: Workspace, row, commit: str, what: str) -> Dict[str, Any]:
    try:
        number = report(ws, "kit maintenance bot %s failed" % row.name,
                        "`%s` failed%s.\n\n```\n%s\n```" % (row.opts["run"], " on `%s`" % commit[:12] if commit else "", what[-3000:]))
    except (errors.KitError, subprocess.SubprocessError, OSError) as exc:
        return {"bot": row.name, "report": None,
                "line": secretguard.scrub("%s: FAILED (%s; the report issue could not be opened: %s)" % (row.name, what[-200:], exc))}
    return {"bot": row.name, "report": number, "line": "%s: FAILED (issue #%d)" % (row.name, number)}


def bot_timeout(row) -> float:
    try:
        value = float(row.opts.get("timeout", BOT_TIMEOUT_S))
    except ValueError:
        return BOT_TIMEOUT_S
    return value if value > 0 else BOT_TIMEOUT_S


def run_bot(ws: Workspace, row, runner_user: Optional[str]) -> Dict[str, Any]:
    """The bot runs as the runner user on its own copy; only its file changes come back, as a patch the Gatekeeper
    applies to a fresh worktree, checks for secrets, and opens as a PR."""
    candidate = tip_candidate(ws)
    runner = runas.for_host(runner_user)
    drop, bundle = make_bundle(ws, candidate)
    run = review.shell_runner(runner.command, runner.env())
    limit = bot_timeout(row)
    try:
        source = runner.prepare(bundle, candidate.commit)
        try:
            code, output = run(row.opts["run"], "", source, limit)
        except subprocess.TimeoutExpired:
            code, output = 124, "ran past timeout=%gs; the bot and everything it started were stopped" % limit
        patch = ""
        if code == 0:
            try:
                patch = run("git add -A && git -c core.quotepath=off diff --cached --binary HEAD", "", source, limit)[1]
            except subprocess.TimeoutExpired:
                code, output = 124, "reading the bot's change ran past timeout=%gs and was stopped" % limit
    finally:
        runner.cleanup()
        shutil.rmtree(drop, ignore_errors=True)
    if code != 0:
        return bot_failed(ws, row, candidate.commit, "exited %d\n%s" % (code, output))
    if not patch.strip():
        return {"bot": row.name, "pr": None, "line": "%s: nothing to change" % row.name}
    branch = "kit/bot-%s" % row.name
    with ws.worktree("bot-" + row.name, candidate.commit) as wt:
        gitutil.run(["apply", "--index", "--binary", "-"], cwd=wt, input_text=patch)
        count = len(gitutil.out(["diff", "--cached", "--name-only"], cwd=wt).splitlines())
        number = commit_and_open(ws, wt, branch, "%s: %s" % (row.name, row.opts.get("title", "routine update")),
                                 "The scheduled task to %s changed %d file%s. Review the generated changes before they reach "
                                 "the project.\n\n## Technical details\n\nThe `%s` bot ran `%s`." %
                                 (row.opts.get("title", "run " + row.name), count, "" if count == 1 else "s", row.name, row.opts["run"]))
    return {"bot": row.name, "pr": number, "line": "%s: PR #%s" % (row.name, number)}
