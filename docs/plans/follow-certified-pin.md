# Plan: follow only a kit the gate let through

## Why

After #38 the poll, nightly, release run, maintenance and dashboard follow `kit.lock` on main's tip. The checksum only proves `kit.pyz` matches `kit.lock`. A commit that reached main without the gate could carry a matching pair, and it would then run as the gatekeeper user, which holds the signing key, before the sweep reverts it. The #38 review raised this, and the Owner chose to merge #38 and fix it next (project thread, 2026-12-17).

## What changes

1. A new module, `kit/pinchain.py`, picks the commit whose `kit.lock` a host follows. It walks main's first-parent line from the commit where `kit.lock` landed. A commit becomes the followed commit when it is:
   - the merge commit a pass certificate names, signed by a host key in the **followed** commit's `kit.lock`, and its pin (`kit.lock` and `kit.pyz`) is either the followed commit's pin or one its own PR changed (the PR head's pin differs from the base it merged into); or
   - an `owner-override:` commit the Owner pushed, by GitHub's push record, the Owner as named in the followed commit's `kit-settings`, under the same field rule with its parent as the base, so an override pushed on top of a sneaked pair does not adopt it. When the followed commit's `kit-settings` names no Owner, the job log says the override is not followed. Not the sweep's list of reported overrides: the sweep reads the Owner from the tip, which an uncertified commit can change.
2. The poll, nightly, release run, maintenance, dashboard and `kit host check` all use it (`Workspace.pin_commit`, `runner.pinned_for_repo`). When newer commits are not followed, the job log says how many, the newest one, and which commit's kit it follows.
3. Jobs cache the followed commit and the commits after it already found not followed (`pin.json` in the repo's host state), so later runs check only new commits. The dashboard and `kit host check` read that cache and never write it.

Why each rule:
- Certificates are keyed by tree. A certified revert PR that undoes an uncertified commit has the same tree as the commit before it, so a tree match alone would vouch for a commit nobody certified. Only the commit the certificate names counts.
- Keys and the Owner come from the followed commit, so an uncertified commit cannot add a host key or change the Owner and then vouch for the next commit.
- A certified merge built on an uncertified commit, or on a branch cut from one, would otherwise carry that commit's pin. A change in the pin is adopted only when the PR itself made it, field by field: every `kit.lock` value (checksum, version, source, each host key) and `kit.pyz` that differs from the followed commit must also differ from the certificate's base. So a host-key PR on top of a sneaked pair, or a checksum line that matches a `kit.pyz` an uncertified commit put on main, adopts nothing; the PR's diff shows exactly what it changes (and `kit.lock` is owner-only).

## Limits

- The dashboard and `kit host check` have no GitHub access, so an Owner override counts for them once a job has followed it (the cache).
- The protection starts once the launcher, and the kit main pins, have this change: a kit from before it reads `kit.lock` at main's tip, so a host does not hand over to one (it runs the launcher's kit instead and says so), and a rollback below this change keeps jobs on the launcher. `kit host check` prints no install line for such a kit either, since as the launcher it would follow the tip again.
- A commit found not followed stays so: a certificate made later for the same tree (a revert PR) never vouches for it anyway, and a push record GitHub named does not change. An override GitHub has no push record for is left out of the cache and checked again each run, and the job log says so.
- A pin change is judged against the base the certificate names, not the PR head, so a PR head that came from a fork and was never fetched on this host does not matter.
- A first walk (a new or standby host, or a deleted `pin.json`) depends on data that may be gone: GitHub keeps push records for a limited time, so an old Owner-override pin change may no longer be verified, and a certificate is stored per tree, so a later certified revert to the same tree can replace the certificate of the commit it restores. The host then follows an older pin until the next certified pin change. Seeding a new host's cache from the active host is filed in the backlog ("seed a new Runner host's certified-pin cache from the active host").
- The first run on a host walks every first-parent commit since `kit.lock` landed and checks each certificate (one `ssh-keygen` per commit). After that the cache keeps it to new commits.
- Settings, proofs and checks still come from main's tip; only which kit runs is changed here. The sweep and the poll read the Owner from the tip, so a commit past the gate can name a new Owner whose override the sweep then reports rather than reverts; hosts do not follow it, and the sweep side is filed in the backlog ("the sweep and the poll read the Owner and settings from main's tip").
- A rewritten target (the followed commit no longer on it) keeps the host on the followed commit's kit, and the job log says so; the start of a rewritten history is not trusted. The Owner checks the history, then deletes `pin.json` to start over. If the followed commit is gone from the clone, jobs fail until then.
- Before any job has run, the dashboard and `kit host check` walk from the start; the dashboard keeps that walk in memory per tip, so it is not repeated every minute.
- A job that hands over logs the not-followed line once, in the launcher; the pinned kit does not repeat it.

## Done when

`tests/test_certified_pin.py`:
- an uncertified commit with a matching `kit.pyz` and `kit.lock`, pushed by the Gatekeeper App, by the Owner without an override line, or with an override line by someone else, is not followed by the jobs or the poll, and the log says so;
- a certified PR that changes the pin is followed;
- an Owner override pin is followed;
- a certified merge or an Owner override on top of an uncertified pin does not adopt it, neither behind a host-key change nor behind a checksum line, and a sneaked host key does not ride in on an unrelated certified merge;
- a kit that was handed over to never hands over again (one hand-over at most), and the flag that says so is taken out of its environment at start, so the full check and other children it runs never see it;
- the dashboard follows the same commit;
- a swapped host key cannot vouch for a forged certificate;
- an override that the sweep reports after an uncertified commit made someone else the Owner is not followed;
- a certified revert does not vouch for the commit whose tree it restores;
- jobs cache the followed commit and the commits after it, readers do not write the cache, and a bad cache starts over;
- an override with no push record is checked again, not cached;
- the poll does not hand over through an older pinned kit to an uncertified pin, and a job stays on the launcher;
- generated histories (certified and uncertified commits, pin changes, certified reverts): the followed pin was always introduced by a vouched commit, and a certified pin change at the tip is followed;
- a rewritten target keeps the host on the followed commit until the Owner deletes the cache, and a cached commit that is gone fails closed;
- the dashboard and host check read the commit a job followed (an Owner override they cannot see themselves);
- host check prints no install line for a pinned kit from before this rule.

On this repo's real main (f58994856a), a walk with no cache and no GitHub access follows the tip (release-6) with nothing skipped: the two merges from before the gate are skipped, and the next certified merge, which kept the pin, picks the walk up again (the walk is in the PR comments).
