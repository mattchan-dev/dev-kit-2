# src

covers: src/
fingerprint: src/=87f2575705b4a5b427d1eaaa99ffe526c9d392ec
last-confirmed: no overview change (help text of kit dashboard --serve only)

The kit itself, one package `src/kit`, shipped as one file `kit.pyz` (Python 3.9+, standard library only).

- Entry: `cli.py` (command registry, help from each command's own definition; no command ever shows a traceback), `friendly.py` (plain-English messages with the exact `sudo ...` command to run), `commands.py` (every `kit` command).
- Settings and rules: `settings.py` (parses `kit-settings`/`kit-todo`), `rules.py` (forbid, restrict, also-update, no-skip over `git grep`).
- Checks: `checks.py` (levels instant / quick check / full check and the built-in checks), `preflight.py` (habit marks, sign-off box), `overview.py` (code-overview freshness), `generate.py` + `roller.py` (generated changelog, backlog index, overview, status line, AGENTS.md block).
- Guards: `secretguard.py` (block and scrub secrets), `guard.py` (agent worktrees only).
- Gate: `runner.py` (poll, supervise the full check as the runner user via `runas.py`, sign with `signer.py`, store `certs.py`, merge, auto-revert), `hosts.py` (Runner host registry, one active host), `lockfile.py` (`kit.lock`: kit checksum and each host's public key), `github.py` (real GitHub and a fake one for tests).
- Host: `host.py` (reads `/etc/kit/host`), `osusers.py` (the only place that looks up OS users, their homes and admin rights; `KIT_FAKE_OS_USERS` replaces the machine's answers in kit's own tests), `hostsetup.py` (`kit host setup` for macOS, Linux and WSL2), `queues.py` (machine-wide express / standard / heavy queues), `dashboard.py` (dark page that polls `/status.json`: a strip of queue and host cards over side-by-side Open PRs and Logs panes with a draggable splitter; log tails read only the last 32 KB of each file; `kit dashboard` opens it in the browser, serving it first when needed; `--no-open` prints the address instead; it always prints the address, reading the service's bookmark with sudo when needed; `--print-url` prints only the address; `--remote` opens another machine's dashboard over an ssh tunnel or the tailnet; the service runs `--serve`).
- Proof (release 2): `proofs.py` (feature and property rows, retry once, required or advisory, evidence collection and the PR comment), `proofcmd.py` (`kit test-drive`, `kit verify`, `kit flaky`, `kit report tests`, `kit ios ...`), `layout.py` (iOS layout rules, ported from 1.x), `appcmd.py` (`kit app create` by GitHub's App manifest flow, `kit host set-app`).
- Doors and review (release 3): `doors.py` (door rows with their locked command, the Owner's yes read from the "kit: door requests" issue), `review.py` (reviewer rows, fresh-session check, trust bound to command and version, last-line verdict, skip agreement notes, per-row timeout, merge rule), `reviewcmd.py` (`kit door`, `kit peer-review`). `runas.shared_dir` makes folders under /tmp that the runner and reviewer users can read.
- Automation (release 4): `automation.py` (stats, the opt-in auto-merge and its five conditions, door slips from trusted authors only), `scheduled.py` (nightly run, release run, maintenance bots; each opens a PR or a report and merges nothing), `autocmd.py` (`kit runner nightly/release-run/maintenance`, `kit stats`); the repo view lives in `dashboard.py`.
- Projects: `install.py` + `templates.py` (`kit install`), `prcmd.py` (`kit pr`), `changelog_cmd.py`, `upgrade.py`, `audit.py` (permission audit).
