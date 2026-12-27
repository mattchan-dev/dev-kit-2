# Plan: picked tests

The Owner approved this plan in the project thread on 2026-12-18; this file records it in the repo.

## Why

`kit check` on the agent's machine ran this repo's whole suite (about 570 tests, around four minutes on the Mac) for
every edit, even a one-line change to one function. The agent waits on that before every push. The Runner's full check
has to run everything; the agent's own loop does not, as long as nothing it skips could have caught the edit.

## What changes

- **`pick=trace` on a check row** (new module `kit/picktests.py`): every local run of that row is traced. A hook first on
  PYTHONPATH records, per test, the functions it ran (in its own process and in every Python process it starts, the
  kit included), the modules it loaded or that the code it ran imports from, the repo files it opened, the repo folders
  it listed, and its outcome. The map lives in the check cache folder (`~/.cache/kit/checks/picks`, or
  `$KIT_CACHE_DIR/picks`), never in git.
- **The next run picks**: it diffs the working tree against the tree of the last pass and runs only the tests that ran
  an edited function, touched a file edited outside any function, opened an edited file, listed a folder that gained or
  lost a file, or belong to a `suite` row's
  `tests=` whose folders changed, plus tests that failed before and tests with a process that never wrote its trace.
  New tests always run.
- **A new or deleted Python file** picks the tests that ran it and the tests that touched any Python file naming its
  module as a word (imports, `importlib` strings, `try: import` fallbacks). Code only reaches a new file through such a
  file or an edit, which is picked anyway.
- **Anything unsure runs every test**: no map, a changed row or test tool, a changed trace hook, a `pick-all=` path,
  kit-settings, a new or deleted Python file whose name is a standard or installed module or a special name
  (`__init__`, `__main__`, `sitecustomize`, `usercustomize`, `conftest`, `setup`), a deleted file other than Python
  that a test used, or a base tree git no longer has.
- **`kit check --all-tests`** (or `KIT_ALL_TESTS=1`) runs every test. A picked pass is never saved in the check cache.
- **Who never picks**: the Runner, the Gatekeeper, CI, the scheduler and any full check run every test.
- **The test runner** (`tests/run_tests.py`) reads `KIT_PICK_FILE` and wraps each test in `kit_trace.begin` and `end`.
- This repo's `tests` row gets `pick=trace pick-all=tests/run_tests.py,scripts/`; a `picked tests` feature row proves
  it end to end in a toy repo; AGENTS.md gets one project-rules line.

## Limits

- A test that starts a Python whose environment drops PYTHONPATH or the `KIT_TRACE_` variables is noticed and runs on
  every check. A Python started through `sudo` or with `-I`/`-E`, and programs that are not Python, are not traced at
  all, so an edit to code that only such a process runs is not picked locally; the Runner's full check still runs it.
  A file named on the command line of a process a test starts (`sh tests/verify.sh`, also inside a `sh -c` string) is
  tied to that test like a file it opened, so an edit to such a script picks the test; files the script itself reads
  are still unseen.
- A Python started through `sh`, `bash`, `zsh`, `dash` or `env` counts as a Python child for that check.
  One started by its shebang (`./script.py`) or through `os.system` is not recognised as Python, so if its environment
  drops the trace variables its code is left out silently. A `forbid` row in this repo stops tests from copying the
  `startswith("KIT_")` scrub; `trace_env.outer_env` is the way to build a child environment.
- A test that relies on a file not existing is not picked when that file is added.
- A test is tied to the repo modules its test file imports, and to the modules and functions its code loaded or ran.
  Code that runs at import time counts only for the first test in a worker that imported its module. So an edit to a
  module-level value, such as a library constant, is an edit outside a function: it picks every test tied to that
  module, which for a widely imported module can be most of the suite. An edit inside a function that ran while a
  module was being imported counts the same way. A memoized function (`functools.lru_cache`) counts only for the tests
  that ran its body; tests that got its cached result are not picked for an edit to it.
- Package data a test reads through `pkgutil.get_data` or from inside a zip (zipimport) raises no `open` event, so it
  is not traced. The kit's own `kit.pyz` holds only Python files, so this repo has no such data today.
- A test that deliberately SIGKILLs a traced Python child leaves a marker, so it runs on every local check; this repo's
  dashboard test stops its server with SIGTERM first for that reason.
- Deleting a test file runs only what else the edit picks; its tests leave the map when the runner no longer has them.
  A test file that imports helpers from the deleted file therefore breaks only on the Runner.
- A Python file a test opens as text and never runs ties the test to every edit of that file; one it also runs (a
  build that packs the code it then runs, say) counts only as code it runs, so packing all of `src/` does not tie a
  test to every edit.
- A folder counts as listed only through `os.listdir` or `os.scandir` (also `glob` and `os.walk`, which use them); a
  test that finds files another way is not picked when one is added. Folders the import system lists while it looks
  for a module, and those Python's traceback code lists while it explains a failed import, are left out, so a new
  module or test file does not pick every test that imported something.
- The trace hook's own files run outside the trace, so this repo's tests row lists them in `pick-all=`.
- The hook changes the code under test a little: a traced child gets a SIGTERM handler where it had none (it still
  ends by the signal), and `sys.setprofile` and `threading.setprofile` are taken. Code that checks for the default
  SIGTERM action or uses a profiler can behave differently in a local check than on the Runner, and tracing slows
  tests, so timing-sensitive tests should wait for what they need rather than sleep.

## Done when

- `tests/test_picktests.py` covers scopes, edits from real git diffs, the run-everything triggers, trace reading, the
  map's base, the hook in real child processes (exit, SIGTERM, exec, SIGKILL, os._exit), the check cache and who picks.
- `kit test-drive --feature "picked tests"` passes, and a local `kit check` on this repo picks a handful of tests for a
  small edit.

## Measured (2026-12-19, MacBook, Python 3.9, 10 workers, 581 tests)

| Run | Tests run | Time |
|---|---|---|
| Plain `cd tests && python3.9 run_tests.py`, no trace | 581 | 170 s |
| `kit check`, traced full run that rebuilds the map | 581 | 233 s |
| `kit check`, no edits since the last pass | 0 | 0.3 s |
| `kit check` after an edit inside `picktests.owner_of` (607 tests by then) | 34 | 4.0 s |
| `kit check` after an edit to `checkcache.cacheable`, which most kit runs reach | 184 | 163 s |

A full traced run costs about 13–37% more than a plain one (another run with other work on the machine: 221 s plain, 249 s
traced), and it happens only when the map has to be rebuilt; `--all-tests` turns picking off, so that run is plain
and leaves the map as it was. A small edit's check printed:
`picked 34 of 607 tests for 1 edited function since the last pass; the Runner's full check runs all 607` (8 tests
in 1.0 s before tests were also tied to the Python files they read as text).
