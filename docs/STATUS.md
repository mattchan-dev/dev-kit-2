# Status

<!-- kit:compliance -->
**Compliant**: the migration to-do list is empty.

Kit release: release-19
<!-- /kit:compliance -->

## Resume here

Check [open PRs](https://github.com/mattchan-dev/dev-kit-2/pulls) before starting work. For a handoff, read the latest Runner result and **To fix** list for the current commit. Leave the next action, any unresolved decision and a link to the evidence on that PR.

- [Changelog](CHANGELOG.md) covers merged work between releases. [Backlog](BACKLOG.md) holds deferred work.
- [Release requests and rollout reports](https://github.com/mattchan-dev/dev-kit-2/issues/49) show the approved build, project pins and host checks. Check the reports for the same release before calling a rollout complete.
- [Setup](setup/start-here.md) covers new machines and projects. Check the [automation guide](setup/automation.md) for job schedules.

## Tests and releases

Run `cd tests && python3.9 run_tests.py` for the full suite with local GitHub fixtures. GitHub runs it on Linux for PRs and pushes to `main`. For an extra Mac run, choose **Actions → Kit macOS tests (manual) → Run workflow**.

When a release is requested, run `kit release` on the Mac from a clean Agent worktree at the certified tip of `main`. It runs the suite and builds twice before asking the Owner to approve the [exact release](setup/doors-and-review.md#one-approval-for-enrolled-projects). Keep the release tag protections in place.

## What local fixtures cannot verify

Local tests cannot confirm that a private evidence link opens, an iOS proof runs on a booted simulator or a [reviewer](setup/doors-and-review.md) can sign in on a new host. The [earlier handoff](https://github.com/mattchan-dev/dev-kit-2/blob/e942a75532eac9962956d0aaf27d1dcb3ab4bc08/docs/STATUS.md#pending-needs-the-owner-or-real-infrastructure) records the original trial tasks.

## Flaky checks

None flagged.
