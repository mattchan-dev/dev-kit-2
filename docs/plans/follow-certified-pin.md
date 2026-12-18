# Plan: follow only a kit the gate let through

## Why

After #38 the poll, nightly, release run, maintenance and dashboard follow `kit.lock` on main's tip. The checksum only proves `kit.pyz` matches `kit.lock`. A commit that reached main without the gate could carry a matching pair, and it would then run as the gatekeeper user, which holds the signing key, before the sweep reverts it. The #38 review raised this, and the Owner chose to merge #38 and fix it next (project thread, 2026-12-18).

## What changes

1. A new module, `kit/pinchain.py`, picks the commit whose `kit.lock` a host follows. It walks main's first-parent line from the commit where `kit.lock` landed. A commit becomes the followed commit when it is:
   - the merge commit a pass certificate names, signed by a host key in the **followed** commit's `kit.lock`, and its pin (`kit.lock` and `kit.pyz`) is either the followed commit's pin or one its own PR changed (the PR head's pin differs from the base it merged into); or
   - an `owner-override:` commit the Owner pushed, by GitHub's push record, the Owner as named in the followed commit's `kit-settings`. Not the sweep's list of reported overrides: the sweep reads the Owner from the tip, which an uncertified commit can change.
2. The poll, nightly, release run, maintenance, dashboard and `kit host check` all use it (`Workspace.pin_commit`, `runner.pinned_for_repo`). When newer commits are not followed, the job log says how many, the newest one, and which commit's kit it follows.
3. Jobs cache the followed commit and the commits after it already found not followed (`pin.json` in the repo's host state), so later runs check only new commits. The dashboard and `kit host check` read that cache and never write it.

Why each rule:
- Certificates are keyed by tree. A certified revert PR that undoes an uncertified commit has the same tree as the commit before it, so a tree match alone would vouch for a commit nobody certified. Only the commit the certificate names counts.
- Keys and the Owner come from the followed commit, so an uncertified commit cannot add a host key or change the Owner and then vouch for the next commit.
- A certified merge built on an uncertified commit, or on a branch cut from one, would otherwise carry that commit's pin. A pin is adopted only when the PR itself changed it, which shows in the PR's diff (and `kit.lock` is owner-only).

## Limits

- The dashboard and `kit host check` have no GitHub access, so an Owner override counts for them once a job has followed it (the cache).
- A commit found not followed stays so: a certificate made later for the same tree (a revert PR) never vouches for it anyway, and GitHub's push record does not change. If GitHub's push record could not be read when an override was first checked, delete `pin.json` to check again.
- The first run on a host walks every first-parent commit since `kit.lock` landed and checks each certificate (one `ssh-keygen` per commit). After that the cache keeps it to new commits.
- Settings, proofs and checks still come from main's tip; only which kit runs is changed here.

## Done when

`tests/test_certified_pin.py`:
- an uncertified commit with a matching `kit.pyz` and `kit.lock`, pushed by the Gatekeeper App, by the Owner without an override line, or with an override line by someone else, is not followed by the jobs or the poll, and the log says so;
- a certified PR that changes the pin is followed;
- an Owner override pin is followed;
- a certified merge on top of an uncertified pin does not adopt it;
- the dashboard follows the same commit;
- a swapped host key cannot vouch for a forged certificate;
- an override that the sweep reports after an uncertified commit made someone else the Owner is not followed;
- a certified revert does not vouch for the commit whose tree it restores;
- jobs cache the followed commit and the commits after it, readers do not write the cache, and a bad cache starts over.
