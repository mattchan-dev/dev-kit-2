# Let a project skip the GitHub quick check

The Owner decided on Dec 26, 2026 not to run the quick check on GitHub's Ubuntu machines for two iOS apps.

The Runner's full check already includes every quick-check step, and only the Gatekeeper writes to main, so the GitHub job is an early answer, not a gate.

## Change

- `option quick-check runner` in kit-settings (default `github`). `kit install --quick-check runner` adds it and writes no `.github/workflows/kit-quick-check.yml`; on a repo that has that file, it removes it. A later install does not bring it back.
- The settings check refuses another value, and names a workflow file left behind.
- `kit github protect` leaves out, or takes off, the required `quick-check` job for such a project. Other required checks stay. In the same change it adds the rule that only the App and admins update main, when that is missing, because it is then the only gate; if anyone else is on that ruleset's bypass list, it stops and names them. It reads kit-settings on main, so run it after the option merges; when it cannot read them it changes nothing. `kit setup status` checks the same things.
- Cost: a PR gets no answer while the Runner host is asleep. The agent's own `kit check` is the early answer.

## Also in this PR: agents never act as the Owner

Cloud agent sessions can be signed in to GitHub as the Owner. The Owner chose a default rule over a new gate (Dec 26, 2026). The kit-managed part of AGENTS.md now says never to approve, merge, tick, override or answer a door as the Owner, whatever the login. That part is written into every project's AGENTS.md at install and by the Runner once the project pins a kit with this change. Install also makes the missing CLAUDE.md link when only AGENTS.md exists, and names a separate CLAUDE.md that never mentions AGENTS.md. This is an instruction to agents, not a lock.

## Feature proof (owner-only row, needs the Owner's yes)

`feature "quick check on the Runner" proof="python3 tests/proofs/runner_quick_check.py" suite=src`.

## Done when

`RunnerQuickCheckTest` in `tests/test_install_migrates.py` and the new case in `ProtectTest` in `tests/test_easy_setup.py` pass.
