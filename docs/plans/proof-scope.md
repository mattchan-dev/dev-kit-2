# Plan: PRs run only the feature proofs they touch or name

## Why

Every PR ran and showed every feature proof, so unrelated PRs carried dashboard screenshots, and the cost of a PR grew with the number of features. The Owner chose (project thread, 2026-12-17): a PR runs a feature's proof only when its row is new or changed, or its proof changed; no `files=` option. The nightly run (automatic) and the release run (manual) drive every feature.

## What changes

- `proofs.touched_features(base kit-settings, head kit-settings, changed paths)` is the one rule. A proof is touched when its row is new or changed, a file its command names changed (normalised path; `-m package.module` names its file), or a helper beside that file changed (a file in the same folder that no other proof names).
- The Runner's full check on a PR runs only touched proofs; the status comment names rows new in the PR (not on the target yet, so the author's evidence shows them) or says in one line that nothing was touched.
- `kit test-drive` runs touched proofs by default, `--all` runs every one. `--changed` and its `suite=` folder mapping are removed; `suite=` on a proof now only groups it in `kit report tests`.
- The nightly and release runs record their results, once per commit of the target, so proofs still graduate to required without a quiet repo graduating them night after night.

## Named features (the Owner, 2026-12-17)

"If that PR fixes or adds a feature then it should show proofs that it works." A PR also runs the proofs of the features it names in its Feature proof mark (`applied: feature "name"`, written by `kit pr --feature "name"`, which test-drives them). An unknown name fails the proofs check; an applied mark that names nothing on a PR touching no row or proof fails the preflight check. A PR with no feature marks the habit skipped with a reason, which puts a line in the Owner's sign-off box, so such a PR never auto-merges.

## Tradeoff (the Owner's choice)

A required or graduated feature a PR does not touch is not run on that PR. If an app-code change breaks it, the PR can merge green (with auto-merge on, unattended), and the next nightly run reports it as an issue. The reviews suggested running required features when their `suite=` folders change, or always running them and showing only touched ones; the Owner kept this rule (auto-merge is off).

## Rollout

No effect until a release with this is pinned in `kit.lock`; this PR is judged by release-4, which still runs every proof on every PR.

## Done when

`tests/test_proof_scope.py`: path spellings and helpers, property rows, an empty scope runs nothing, an untouched required feature does not run on the PR and the nightly run catches its break, only the touched feature shows, a new row is named, test-drive default and `--all`, release and nightly runs count toward graduation.
