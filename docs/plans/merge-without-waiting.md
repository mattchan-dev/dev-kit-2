# Merge approved PRs while the Runner is busy

Aim for about three minutes from approval to merge when the certificate is current and the gate is clear. Keep the poll's merge step. Give `kit runner merge-ready --all` its own 120-second job in `hostsetup.JOBS` on launchd and systemd, including WSL. Support `--repo` for one project.

## What can overlap

The Git lock belongs to one repo. The poll releases it during the full check and peer review. The PR lock stays held throughout. One lock order needs fixing first. Auto-revert can hold the state lock and then take the Git lock to open a revert PR. Merge takes those locks in the opposite order. Use Git before state consistently in the poll and sweep, and test the overlap.

## One merge gate

- Visit repos in sequence. Check the certified pin and its checksum as the poll does. Use the kit's capability list to skip older pins with one clear line. Report real failures and continue to the next repo.
- Read the host registry without registering or finishing a drain. Only the active host takes work. Use the poll's open PR filter for author and target. Try the same PR lock without waiting. Under it, confirm the PR is still open and look up the saved pass for its number, current target tip and head. Never start a check, review or proof.
- Share the poll's merge step. Under the Git lock confirm the host can take work and call `runner.merge()` with the same auto-merge status. Leave approval, review, sign-off, To fix, owner-only files, certificate verification and secret scanning there. Call `record_proofs` once after success.
- If main advances during a check, the existing merge fetches again and refuses the old certificate. The next poll checks the new pair. The merge job never rebuilds it.

## Evidence and rollout

Start in `tests/test_parallel_runner.py` with two sandbox repos. Hold one check open, approve a certified PR in the other and prove it merges before the check ends. Cover lock contention, a single merge and proof record, a moving main and recheck, changed heads, failed or absent passes, missing approval, standby and draining hosts, mixed pins, repo failures and both setup previews.

Extend `tests/models/pr_lifecycle.py` to explore both contenders taking the PR lock and revalidating after a push or main change. Extend the existing merge gate proof through the verify driver. Use `/usr/bin/python3` (3.9), `kit test-drive` and `kit check`. Sandbox ordering proves independence. Live timing needs a deployed Runner.

Update the setup guide and PR body. After merge the Owner cuts a release, upgrades each repo, ensures the launcher has the new command and runs `sudo kit host setup --apply` once per Runner host.

## Limit full checks and require a finished review

A PR gets one hour of execution time for its full check, starting when it has a heavy slot. Stop the active command group on expiry, clean up, publish a failing verdict and sign nothing. The wait for a slot and the separate reviewer timeout are outside that hour. Cover several rows sharing a deadline and a proof that hangs.

A saved pass can appear before the poll finishes reviewing. Require a finished, isolated review from at least one tested tool for the exact PR head and target tip, even with advisory reviewers and Owner approval. Keep the existing exemptions for repos without reviewer rows and target-approved skip scopes. An Owner request cancels the skip. An override can resolve disagreement only after a review finishes. A failed tool, missing session, untested command or stale version cannot stand in for a verdict. Give the Owner the recovery command in the sign-off box.

Use the existing tests for the review gate, the queue and the sandbox. Prove the faster job cannot use a pass while review is missing, and check the normal poll and manual merge use the same rule. Preserve trusted approvals and the existing rules for sign-off items and overrides.
