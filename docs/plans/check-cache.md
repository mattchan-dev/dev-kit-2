# Plan: kit check reuses a pass on the exact same code

## Why

`kit check` ran the whole test suite (about 6 minutes) again even when nothing had changed, for example right after `kit test-drive` or when an agent checks twice before `kit pr` (#28). This plan is written after the fact, for the release-7 review. A check that already passed on exactly the same inputs can be skipped safely; anything less exact cannot.

## What changes

- A new module, `kit/checkcache.py`, keys each project check (a `check` row) on everything that can change its result: the working tree (committed, edited and untracked files with their modes, minus git-ignored files), the row, the kit's own code, the Python runtime, the user, `PATH`, the `KIT_*` variables that change behaviour, the variables that steer language tools (`PYTHON*`, `VIRTUAL_ENV`, `NODE*`, `GO*`, `LD_*`, `LANG` and the like), and `/bin/sh` plus every tool the command names.
- `kit check` on an agent's machine looks the key up before running a check row. A hit prints "cached: passed on this exact tree at <time> in <n>s" and skips the run; a miss runs it and saves the result only when it passed and left the tree unchanged.
- Opt-outs: `kit check --no-cache`, `KIT_NO_CACHE=1`, and `cache=no` on a row. New settings files carry a comment that says when to use `cache=no`.
- The cache lives in `~/.cache/kit/checks` (or `KIT_CACHE_DIR`), in a folder only the user can read. A corrupt entry counts as a miss.

Why each rule:
- Only passes are saved: a failure must always be seen again.
- A check that changes the tree is not saved: its pass was on different files than the ones now there.
- The Runner, the Gatekeeper, the scheduler, CI and the Runner host's own users never use the cache, so a pass certificate always comes from a fresh run of every check.

## Limits

- Git-ignored files are not part of the key (hashing a virtualenv or `node_modules` on every check would cost more than it saves). A check that depends on them sets `cache=no`.
- Any edit runs every check row again in full. Running only the tests related to the edited files is a separate change (the Owner asked for it on #28).
- Only `check` rows are cached; kit's built-in checks are fast and always run.

## Done when

- `tests/test_checkcache.py`: the key changes with the tree, the row, `PATH`, `KIT_*` and the tool variables, and not with queue or cache variables; who never uses the cache; reuse on the same tree; fresh runs after an edit, a new file or a mode change; failures and tree-changing checks never saved; `cache=no`; a corrupt entry runs fresh; the folder is private; the real git index is untouched.
- A feature proof, `check cache`, times a cold `kit check`, a re-run on the same code, a 1-line edit, the edit undone, and `--no-cache` on a sandbox with a 4-second check.
