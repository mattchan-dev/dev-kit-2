# src

covers: src/
fingerprint: src/=afd4a215b0c2106ae20e2b8fd122a8e275479209

The kit itself, one package `src/kit`, shipped as one file `kit.pyz` (Python 3.9+, standard library only).

- Entry: `cli.py` (command registry, help from each command's own definition), `commands.py` (every `kit` command).
- Settings and rules: `settings.py` (parses `kit-settings`/`kit-todo`), `rules.py` (forbid, restrict, also-update, no-skip over `git grep`).
- Checks: `checks.py` (levels instant / quick check / full check and the built-in checks), `preflight.py` (habit marks, sign-off box), `overview.py` (code-overview freshness), `generate.py` + `roller.py` (generated changelog, backlog index, overview, status line, AGENTS.md block).
- Guards: `secretguard.py` (block and scrub secrets), `guard.py` (agent worktrees only).
- Gate: `runner.py` (poll, supervise the full check as the runner user via `runas.py`, sign with `signer.py`, store `certs.py`, merge, auto-revert), `hosts.py` (Runner host registry, one active host), `lockfile.py` (`kit.lock`: kit checksum and each host's public key), `github.py` (real GitHub and a fake one for tests).
- Host: `host.py` (reads `/etc/kit/host`), `hostsetup.py` (`kit host setup` for macOS, Linux and WSL2), `queues.py` (machine-wide express / standard / heavy queues), `dashboard.py`.
- Projects: `install.py` + `templates.py` (`kit install`), `prcmd.py` (`kit pr`), `changelog_cmd.py`, `upgrade.py`, `audit.py` (permission audit).
