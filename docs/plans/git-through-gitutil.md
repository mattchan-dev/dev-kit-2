# Every git call goes through gitutil

Asked by the Owner on Dec 26, 2026, as the follow-up to backlog ticket B-033.

## Why

`gitutil.as_user` makes the kit run git as another user, so an admin reads a clone as its owner and never as root. That only held for calls made through gitutil. Six files started git by themselves, so the promise depended on nobody calling them inside such a block. The rule against that went in with six exceptions; this PR removes them.

## What changes

- The direct calls in `checks`, `dashboard`, `github` (the fake GitHub), `overview`, `runas` and `secretguard` go through gitutil. So do two calls the rule's text did not match: the rules check's `git grep` and the push scan's `git log`.
- gitutil gains what those calls need: `run_bytes` returns bytes for file names and contents, and with `private` its error quotes nothing git printed.
- The `forbid` row in kit-settings keeps one exception, gitutil itself.
- The overview merge works on scratch files the caller just made, which another user cannot open and which are in no repo. It steps out of the block with `gitutil.as_caller`.
- A secret scan whose git command fails now stops with an error. Before, no output read as a clean scan. A push over a remote commit the clone does not have failed that way, so all of its history is now scanned. The scan reads each line the push hook gets whatever the ref names hold, stops on one it cannot read, and sees a secret after a form feed too.
- Inside `as_user`, `sudo` exits 1 when it does not run git, which reads like "no match" from `git grep`. `sudo` says why and git says nothing, so an exit of 1 with a message is now an error, for every caller.
- A test checks literal Git argument lists and tuples, including the ones Kit stores in variables or joins with other arguments. The forbid row catches the most common spelling immediately. Dynamic commands and shell scripts are outside this test.
- One call stays as it is: the Runner user's fetch of the candidate in `runas.OtherUser`, which already runs under its own `sudo` with its own environment.

Outside an `as_user` block the same git commands run with the same arguments.

## Also in this PR: three points left from the review of `kit github protect`

- A ruleset pattern with more path parts, such as `refs/tags/release-old/*`, counted as inside `refs/tags/release-*`. It reaches other tags, so it now counts as other tags (9af524c4).
- When GitHub did not name the default branch, a `~DEFAULT_BRANCH` exclusion was read as some other branch and main could stay unprotected. The plan now stops (73302ed1).
- The three checks on a pattern (covers all, covers only, may leave out) each read patterns their own way. They now share one reading, `pattern_shape`, with `*` kept inside one path part (c54ac09e).

## Done when

- The rules check passes with gitutil as the only exception, and the regression test catches the direct Git command lists used before the migration.
- Inside `as_user`, the secret scans and the rules grep start git through `sudo` as that user, and the overview merge still merges (tests).
- A secret scan whose git command fails raises an error (test).
- A diff with bytes that are not UTF-8 is still scanned and a secret beside those bytes is found (test).
- The protect plan refuses to change a release-tags ruleset that also names `refs/tags/release-old/*`, leaves such a pattern alone as an exclusion, and stops when the default branch is unknown (tests).
