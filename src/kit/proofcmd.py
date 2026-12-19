"""Release 2 commands: `kit test-drive`, `kit verify`, `kit flaky`, `kit report tests`, `kit report hotspots` and the iOS helpers."""
import argparse
import json
import os
import shutil
import sys
from typing import Dict, List, Optional

from kit import checks, errors, gitutil, guard, layout, proofs, queues, rules, runner, sweep
from kit.cli import command, opt
from kit.settings import Settings, load


def _root_settings():
    root = gitutil.toplevel()
    return root, load(os.path.join(root, "kit-settings"))


def published_status(root: str) -> Dict:
    """refs/kit/status from the project's own repo (upstream, else origin), for the proof history and flaky counts."""
    for remote in ("upstream", "origin"):
        got = gitutil.run(["fetch", "-q", "--no-tags", remote, "+refs/kit/status:refs/kit/remote-status"], cwd=root, check=False)
        if got.returncode == 0:
            raw = gitutil.show("refs/kit/remote-status", "status.json", cwd=root)
            try:
                return json.loads(raw) if raw else {}
            except ValueError:
                return {}
    return {}


def touched_here(root: str, base: Optional[str]) -> Optional[Dict[str, str]]:
    """The features this branch touches (row new or changed, or proof changed) against base; None without a base."""
    if not base:
        return None
    path = os.path.join(root, "kit-settings")
    if not os.path.isfile(path):
        raise errors.KitError("no kit-settings here, so there are no feature rows to test-drive. Run `kit install` first")
    changed = sorted(set(gitutil.changed_paths(base, "HEAD", cwd=root)) | set(gitutil.working_changes(root)))
    with open(path, encoding="utf-8") as handle:
        start = gitutil.out(["merge-base", base, "HEAD"], cwd=root)
        return proofs.touched_features(gitutil.show(start, "kit-settings", cwd=root), handle.read(), changed)


@command("test-drive", "Run the feature proofs like a user would and save the evidence (screenshots, video, diagrams, logs)",
         "kit test-drive --feature \"sign in\"",
         [opt("--feature", action="append", help="only this feature or property (repeatable; default: the ones this branch touches)"),
          opt("--all", action="store_true", help="every feature and property, like the release run"),
          opt("--seed", type=int, help="seed for property tests (a failure prints the one to reproduce it)"),
          opt("--base", help="compare with this ref to find the touched features (default: upstream/main, then origin/main)")],
         runnable_example=False)
def cmd_test_drive(args) -> int:
    from kit import commands
    root, settings = _root_settings()
    guard.refuse_in_main_clone(root, "kit test-drive")
    known = [p.name for p in proofs.all_proofs(settings)]
    for name in args.feature or []:
        if name not in known:
            raise errors.KitError("no feature or property named %r; kit-settings has: %s" % (name, ", ".join(known) or "none"))
    touched = None
    if not args.feature and not args.all:
        touched = touched_here(root, args.base or commands.default_base(root, settings.targets()[0]))
    history = published_status(root).get("proof_history", [])
    ctx = checks.Context(root, settings, base=None, role="agent", history=history, only=args.feature, seed=args.seed,
                         touched=touched)
    result = checks.run_builtin("proofs", ctx)
    print(checks.render("test-drive", [result]))
    print("\nEvidence: %s (summary.json; `kit pr` puts the summary in the PR body)" % os.path.relpath(ctx.evidence_root, root))
    return 0 if result.ok else 1


@command("verify", "Run the shared verify driver (the one script that drives the product like a user) with an evidence folder",
         "kit verify -- open-home",
         [opt("args", nargs=argparse.REMAINDER, help="arguments for the driver")], runnable_example=False)
def cmd_verify(args) -> int:
    root, settings = _root_settings()
    rows = settings.of("verify")
    if not rows or not rows[0].opts.get("driver"):
        raise errors.KitError("no verify driver: add `verify driver=tests/verify.sh` to kit-settings (Owner)")
    driver = os.path.join(root, rows[0].opts["driver"])
    evidence = os.environ.get("KIT_EVIDENCE_DIR") or os.path.join(root, proofs.EVIDENCE_DIR, "verify")
    os.makedirs(evidence, exist_ok=True)
    env = dict(os.environ, KIT_EVIDENCE_DIR=evidence, KIT_VERIFY=driver)
    result = queues.run("standard", ["/bin/sh", driver] + passthrough(args.args), check="verify", cwd=root, env=env)
    sys.stdout.write(result.output)
    return result.code


@command("flaky", "Flaky report: each proof's runs, retries and retry rate on the target; flags the ones over the limit",
         "kit flaky", [opt("--json", action="store_true", help="print JSON")])
def cmd_flaky(args) -> int:
    root, settings = _root_settings()
    history = published_status(root).get("proof_history", [])
    report = runner.flaky_report(settings, history)
    if args.json:
        print(json.dumps(report, indent=1))
        return 0
    lim = proofs.limits(settings)
    print("Proofs on the target (required after %d green runs with under %.0f%% retries):" % (lim["min_runs"], lim["max_retry"] * 100))
    if not report:
        print("  none yet (`feature` rows)")
    for item in report:
        print("  %-28s runs %3d  green %3d  retried %2d (%4.1f%%)  %s%s" % (
            item["feature"], item["runs"], item["green"], item["retried"], item["retry_rate"] * 100,
            "required" if item["required"] else "advisory", "  FLAGGED flaky" if item["flagged"] else ""))
    return 0


def old_code_report(root: str, settings: Settings) -> List[Dict]:
    """Per suite: code files that no test or proof mentions by name. Old code is wrapped, not rewritten; this shows where."""
    tracked = gitutil.tracked_files(cwd=root)
    test_files = [p for p in tracked if "test" in p.lower() or p.startswith("tests/")]
    test_text = ""
    for path in test_files:
        try:
            with open(os.path.join(root, path), encoding="utf-8", errors="replace") as handle:
                test_text += handle.read() + "\n"
        except OSError:
            pass
    for proof in proofs.all_proofs(settings):
        test_text += (proof.command or "") + "\n"
    report = []
    for suite in settings.of("suite"):
        folders = suite.list_opt("folders")
        code = [p for p in tracked if rules.in_any(p, folders) and p not in test_files and os.path.splitext(p)[1] in sweep.CODE_EXT]
        untested = [p for p in code if os.path.splitext(os.path.basename(p))[0] not in test_text]
        report.append({"suite": suite.name, "folders": folders, "code_files": len(code), "untested": untested,
                       "checks": [r.name for r in settings.of("check") if r.opts.get("suite") == suite.name],
                       "features": [p.name for p in proofs.all_proofs(settings) if p.suite == suite.name]})
    return report


@command("report tests", "Old-code test report: per suite, code files no test or proof mentions, and its checks and features",
         "kit report tests", [opt("--json", action="store_true", help="print JSON")])
def cmd_report_tests(args) -> int:
    root, settings = _root_settings()
    report = old_code_report(root, settings)
    if args.json:
        print(json.dumps(report, indent=1))
        return 0
    print("# Old-code test report\n")
    if not report:
        print("No `suite` rows in kit-settings yet.")
    for item in report:
        print("## %s (%s)\n" % (item["suite"], ", ".join(item["folders"])))
        print("- %d code files, %d with no test or proof that names them" % (item["code_files"], len(item["untested"])))
        print("- checks: %s; features: %s" % (", ".join(item["checks"]) or "none", ", ".join(item["features"]) or "none"))
        for path in item["untested"][:50]:
            print("  - %s" % path)
        print("")
    return 0


@command("report hotspots", "Parsers, text round trips and state machines in all of the code, and whether a property or model row covers each",
         "kit report hotspots", [opt("--json", action="store_true", help="print JSON")])
def cmd_report_hotspots(args) -> int:
    root, settings = _root_settings()
    report = sweep.find(root, settings)
    print(json.dumps(report, indent=1) if args.json else "\n".join(sweep.render(report)))
    return 0


def passthrough(args: List[str]) -> List[str]:
    return args[1:] if args[:1] == ["--"] else args


def xcrun(args: List[str], label: str) -> int:
    if not shutil.which("xcrun"):
        raise errors.KitError("xcrun not found: iOS commands need macOS with Xcode (the Runner host is a Mac)")
    result = queues.run("heavy", ["xcrun"] + args, check=label)
    sys.stdout.write(result.output)
    return result.code


@command("ios simctl", "Run `xcrun simctl` in the heavy queue (scripts call this, never simctl directly)",
         "kit ios simctl list devices", [opt("args", nargs=argparse.REMAINDER)], runnable_example=False)
def cmd_ios_simctl(args) -> int:
    return xcrun(["simctl"] + passthrough(args.args), "simctl")


@command("ios xcodebuild", "Run `xcodebuild` in the heavy queue (scripts call this, never xcodebuild directly; put -- before its options)",
         "kit ios xcodebuild -- -list", [opt("args", nargs=argparse.REMAINDER)], runnable_example=False)
def cmd_ios_xcodebuild(args) -> int:
    return xcrun(["xcodebuild"] + passthrough(args.args), "xcodebuild")


@command("ios screenshot", "Save a screenshot of the booted simulator into this proof's evidence folder",
         "kit ios screenshot home-screen",
         [opt("name", help="file name without .png"), opt("--device", default="booted")], runnable_example=False)
def cmd_ios_screenshot(args) -> int:
    folder = os.environ.get("KIT_EVIDENCE_DIR")
    if not folder:
        raise errors.KitError("KIT_EVIDENCE_DIR is not set: call this from a proof that `kit test-drive` runs")
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in args.name) or "screenshot"
    os.makedirs(folder, exist_ok=True)
    return xcrun(["simctl", "io", args.device, "screenshot", os.path.join(folder, safe + ".png")], "ios screenshot")


@command("ios layout", "Check a screen's element frames (a layout dump) against a rules file; prints PASS or FAIL lines",
         "kit ios layout --rules layout_rules.json --dump dump.json --state home",
         [opt("--rules", required=True), opt("--dump", required=True), opt("--state", required=True),
          opt("--orientation", default="portrait", choices=layout.ORIENTATIONS), opt("--token"), opt("--text-size"),
          opt("--where", default=""), opt("--probe", action="store_true")], runnable_example=False)
def cmd_ios_layout(args) -> int:
    argv = ["--rules", args.rules, "--dump", args.dump, "--state", args.state, "--orientation", args.orientation,
            "--where", args.where]
    for flag, value in (("--token", args.token), ("--text-size", args.text_size)):
        if value is not None:
            argv += [flag, value]
    return layout.main(argv + (["--probe"] if args.probe else []))
