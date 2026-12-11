# src

covers: src/
fingerprint: src/=8dbf5cde468cabf592b94eea3bee0367d24650d0

The kit itself, one package `src/kit`, shipped as one file `kit.pyz` (Python 3.9+, standard library only).

- Entry: `cli.py` (command registry, help from each command's own definition), `commands.py` (every `kit` command).
- Settings and rules: `settings.py` (parses `kit-settings`/`kit-todo`), `rules.py` (forbid, restrict, also-update, no-skip over `git grep`).
- Checks: `checks.py` (levels instant / quick check / full check and the built-in checks), `preflight.py` (habit marks, sign-off box), `overview.py` (code-overview freshness), `generate.py` + `roller.py` (generated changelog, backlog index, overview, status line, AGENTS.md block).
- Guards: `secretguard.py` (block and scrub secrets), `guard.py` (agent worktrees only).
- Gate: `runner.py` (poll, supervise the full check as the runner user via `runas.py`, sign with `signer.py`, store `certs.py`, merge, auto-revert), `hosts.py` (Runner host registry, one active host), `lockfile.py` (`kit.lock`: kit checksum and each host's public key), `github.py` (real GitHub and a fake one for tests).
- Host: `host.py` (reads `/etc/kit/host`), `hostsetup.py` (`kit host setup` for macOS, Linux and WSL2), `queues.py` (machine-wide express / standard / heavy queues), `dashboard.py`.
- Proof (release 2): `proofs.py` (feature and property rows, retry once, required or advisory, evidence collection and the PR comment), `proofcmd.py` (`kit test-drive`, `kit verify`, `kit flaky`, `kit report tests`, `kit ios ...`), `layout.py` (iOS layout rules, ported from 1.x), `appcmd.py` (`kit app create` by GitHub's App manifest flow, `kit host set-app`).
- Doors and review (release 3): `doors.py` (door rows, the Owner's yes read from the "kit: door requests" issue), `review.py` (reviewer rows, fresh-session check, trusted tools, accepted skips, merge rule), `reviewcmd.py` (`kit door`, `kit peer-review`).
- Projects: `install.py` + `templates.py` (`kit install`), `prcmd.py` (`kit pr`), `changelog_cmd.py`, `upgrade.py`, `audit.py` (permission audit).
