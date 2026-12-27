# Every git call goes through gitutil

Asked by the Owner on Dec 26, 2026, as the follow-up to backlog ticket B-033.

## Why

`gitutil.as_user` makes the kit run git as another user, so an admin reads a clone as its owner and never as root. That only held for calls made through gitutil. Six files started git by themselves, so the promise depended on nobody calling them inside such a block. The rule against that went in with six exceptions; this PR removes them.

## What changes

- The direct calls in `checks`, `dashboard`, `github` (the fake GitHub), `overview`, `runas` and `secretguard` go through gitutil. So do two calls the rule's text did not match: the rules check's `git grep` and the push scan's `git log`.
- gitutil gains two things those calls need: `run(..., lossy=True)` reads output that is not UTF-8 instead of failing, and `run_bytes` returns bytes for file names and contents.
- The `forbid` row in kit-settings keeps one exception, gitutil itself.
- One call stays as it is: the Runner user's fetch of the candidate in `runas.OtherUser`, which already runs under its own `sudo` with its own environment.

Nothing a user sees changes. Outside an `as_user` block the same git commands run with the same arguments.

## Also in this PR: three points left from the review of `kit github protect`

- A ruleset pattern with more path parts, such as `refs/tags/release-old/*`, counted as inside `refs/tags/release-*`. It reaches other tags, so it now counts as other tags (9af524c4).
- When GitHub did not name the default branch, a `~DEFAULT_BRANCH` exclusion was read as some other branch and main could stay unprotected. The plan now stops (73302ed1).
- The three checks on a pattern (covers all, covers only, may leave out) each read patterns their own way. They now share one reading, `pattern_shape`, with `*` kept inside one path part (c54ac09e).

## Done when

- The rules check passes with gitutil as the only exception, and fails on a new direct call.
- Inside `as_user`, the secret scans, the rules grep and the overview merge start git through `sudo` as that user (test).
- A diff with bytes that are not UTF-8 is still scanned (test).
- The protect plan refuses to change a release-tags ruleset that also names `refs/tags/release-old/*`, leaves such a pattern alone as an exclusion, and stops when the default branch is unknown (tests).
