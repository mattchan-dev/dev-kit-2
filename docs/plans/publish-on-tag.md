# Publish on tag: the kit release workflow publishes kit.pyz from the release door's tag

Asked by the Owner on Dec 18, 2026 (thread "Publish kit releases automatically on tag"); the Owner said yes to this plan the same day. Goes after docs/plans/release-door.md.

## Goal

A release needs no terminal: the Agent opens the release door, the Owner comments `kit door yes <id>`, the Gatekeeper tags `release-N`, and GitHub Actions publishes kit.pyz and kit.pyz.sha256 as that tag's GitHub release.

## Change

1. The Agent pushes under its own login, not `x-access-token` (`RealGitHub.git_env`); GitHub refuses a personal token sent as `x-access-token` for pushes that touch `.github/workflows/`. The Gatekeeper App keeps `x-access-token`.
2. `scripts/publish_release.py build|publish --tag release-N --tag-checkout DIR [--manual --started-by LOGIN]`, run from the default branch's checkout so a tag older than the script publishes too; the tag checkout's HEAD must be the tag's commit. `build` (read-only job) runs the tag's tests on Python 3.9, builds kit.pyz twice and refuses if they differ. `publish` (the only job that can write) runs no code from the tag: it checks the build job's kit.pyz against its kit.pyz.sha256; finds the tag request the Gatekeeper honoured for this tag in "kit: door requests" (only unedited comments from the Owner, the Agent and the Gatekeeper count) and refuses unless its commit is the tag's and its sha256 is this build's. A tag with no door record is published only with `--manual`, honoured only when the run was started (or re-run) by the Owner named in the default branch's kit-settings. Creates the GitHub release with `kit.pyz` and `kit.pyz.sha256` (`<hash>  kit.pyz`), or adds missing files to an existing one; a different kit.pyz already published is refused, never replaced (no `--clobber`).
3. `.github/workflows/kit-release.yml` (owner-only): on push of `release-*` tags, and by hand ("Run workflow", passes `--manual` and `github.triggering_actor`) for an existing tag. Two jobs: `build` with `contents: read` runs the tag's code and hands kit.pyz over as an artifact; `publish` with `contents: write` runs only default-branch code. Each checks out the default branch for the script and the tag into its own folder; every action is pinned to a commit SHA. Permissions `contents: write`, `issues: read`.
4. `kit-settings` (owner-only): `feature "publish on tag"` with tests/proofs/publish_on_tag.py; the name goes in docs/GLOSSARY.md.
5. Docs: docs/setup/doors-and-review.md step 5 and the manual run, docs/STATUS.md.

## Owner steps

Approve the PR. Required: the `release-*` tag ruleset (only the Gatekeeper App creates; no delete or move). On a tag push GitHub runs the workflow file from the tagged commit, so whoever can create a `release-*` tag on a commit of their own can change the check; the ruleset is what stops that. After it merges, publish release-7 (tagged before the workflow existed) with Run workflow. Optional: immutable releases in the repo settings.

## Done when

`tests/test_publish_release.py`: a door tag whose build matches the yes is published with its checksum file; a different build is refused; no door record is refused unless manual; edited or foreign door records do not count; a record for another commit is refused; a published kit.pyz is never replaced; a rerun adds only what is missing; gh is never asked to clobber. The feature proof `publish on tag` runs the door, the Gatekeeper's tag and the publish in a scratch repo with a fake GitHub and a fake gh.
