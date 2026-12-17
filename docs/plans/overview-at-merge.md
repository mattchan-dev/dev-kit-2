# Overview fingerprints at merge time

Problem: every `docs/overview/<area>.md` has one `fingerprint:` line per area, so nearly every PR edits the same line and
each merge to main makes the other open PRs conflict ("does not merge cleanly"). Long multi-file bullets and one-line
paragraphs in the area text conflict the same way.

Fix:

1. `kit overview confirm` (and `kit pr`, for areas the branch edited or already noted) writes a per-branch note
   `docs/overview.d/<area>--<branch-slug>.md` (area, the covered paths' hashes at the branch's tree, optional no-change
   reason) instead of editing the area file.
2. The Runner folds notes while it builds the candidate (`generate.fold_overview_notes`): it writes each noted area's
   `fingerprint:` line as the hashes at the candidate tree and its `last-confirmed:` line, then deletes the notes. Those
   lines are generated from now on (the generated CODE_OVERVIEW.md and the area template say so).
3. The overview check stays strict: an area whose covered paths changed is fresh only when a note in the PR head matches
   the hashes at the PR head, or (PRs from before notes) its own `fingerprint:` line does. Uncovered new top folders
   still fail; a note for a missing area fails.
4. Area text is one bullet per covered file, sorted by file name, with a blank line between bullets (git merges edits
   to two bullets cleanly only when an unchanged line separates them). The overview check enforces it on area files a
   PR changes.
5. `kit overview migrate` moves a branch made before notes onto them: merges the target, takes its fingerprint lines,
   folds the branch's own text edits into the new layout with `git merge-file` where it can, saves the edits it could
   not fold under `.git/kit-overview-migrate/` and says so, writes the notes and commits.

Done when (tests/test_overview_notes.py): two PRs both change app/ and the overview; the first merges; the second still
merges cleanly and the Runner certifies it with no new push. A PR changing app/ with no note fails the overview check. A
legacy PR with a fresh fingerprint line still passes. Proof: the `overview merges cleanly` feature row.

Rollout: no effect until a release with this is pinned in `kit.lock`. Then each still-open PR runs
`kit overview migrate` and `kit pr` once.
