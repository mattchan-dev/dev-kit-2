# Plan: run 2-3 full checks at once per host, and the tests in parallel

## Why

A Runner host checks one PR at a time: the heavy queue had one lock file, `runner poll` went through the open PRs one after another in one process, and the scheduler never overlaps polls. The tests were one serial `unittest discover` (356 tests, 581 s on a 4-core box; 152 s with 4 test files at once, all passing). The 16-core ThinkPad sat mostly idle. The Owner approved this plan on Dec 18, including the change to the `tests` row in kit-settings and the AGENTS.md test line, and asked for the standard queue to grow per host too.

Bug found on the way: `kit runner poll --all` called `poll` per repo, and `poll` replaced the process (`os.execv`) with the pinned kit for the first repo whose pin differed, so later repos were skipped that round.

## What changes

Per-host slots:
- Heavy slots default to `os.cpu_count() // 6`, at least 1 and at most 3 (ThinkPad 2, a Mac under 12 cores 1). Standard slots default to `max(3, os.cpu_count() // 4)` (ThinkPad 4, smaller hosts 3). Express stays at 15.
- A host config row `queue heavy slots=N` or `queue standard slots=N` overrides the default (host file, not kit-settings: it is about the machine). `KIT_QUEUE_<NAME>_SLOTS` still wins. Heavy lock files become `heavy-0` to `heavy-<N-1>`, like standard's.
- The dashboard says how many run at a time ("2 at a time", "one at a time").

Poll:
- The parent poll does the usual first steps (fetch, hand-over, host registry, auto-revert, release tags, auto-merge status), then checks the open PRs, each in its own child process (`runner poll --repo R --pr N --judged`), as many at once as heavy slots. Each child keeps the PR lock, its worktree and temp folders, and posts its own comments, review, marks and merge. The parent merges the children's summaries into the published status.
- Processes, not threads: the supervisor sets `KIT_ROLE` in `os.environ`.
- The shared gatekeeper clone takes one git writer at a time (`Workspace.git_lock`, re-entrant within a process): clone and config, fetch, worktree add and remove, candidate ref and bundle, certificate and evidence refs, pushes, the status ref and the host registry read.
- Each check gets `KIT_CPUS` = cores // heavy slots in the runner user's environment.
- The `kit:priority` label now decides which check starts first, not which PR merges first.
- If two PRs pass at once, the second's merge sees main moved and refuses; the next poll checks it again on the new tip. Each merge (fetch, tip and certificate checks, push) holds the clone's git lock, so the two never interleave; a push that is not a fast-forward is refused by git anyway.
- The hand-over to the pinned kit runs as a child process (with the hand-over flag), and its summary is returned, so `--all` goes on to the next repo.

Tests:
- `tests/run_tests.py`, standard library only: discovers every test, runs one test per task in `KIT_CPUS` workers (else one per core), longest first by the last run's times (`tests/.test-times.json`, git-ignored; tests with no time go first), one combined report, exit 1 when any test fails or errors.
- kit-settings `check tests` runs `cd tests && python3 run_tests.py`; AGENTS.md says the same.

## Limits

- The Runner runs the tests in a fresh copy, so it has no times file and uses discovery order (still split per test).
- On a host with 2 or more heavy slots, two simulator or Xcode jobs can run at once. The Mac stays at 1.
- The template sandbox's test row is out of scope.
- The heavy lock file is renamed from `heavy` to `heavy-0`. While a host moves from an older pinned kit to this one, a heavy job of each kit can run at once (each locks a different file); on the 1-slot Mac that can mean two simulator or Xcode jobs at once until the older kit's job ends.

## Done when

- `tests/test_parallel_runner.py`: slot counts from cores, the host row and the env; the dashboard text; two heavy slots held at once; two PRs checked at once on a 2-slot host and each once; two that pass at once: one merges, the other is refused (main moved) and checked again next poll; a PR another run holds is left alone; `runner poll --all` with a hand-over reaches every repo; `run_tests.py` reports a planted failure and error and exits 1.
- Feature proof `parallel full checks` (`tests/proofs/parallel_checks.py`): two 3-second checks overlap on a 2-slot host and run one after the other on a 1-slot host; log and timings in `KIT_EVIDENCE_DIR`.
