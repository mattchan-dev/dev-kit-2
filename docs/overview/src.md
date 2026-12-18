# src

covers: src/
fingerprint: src/=244e63cd61064b0505a3b4be4d699f9cbb839051
last-confirmed: fix-proof-only-changed-features

The kit itself, one package `src/kit`, shipped as one file `kit.pyz` (Python 3.9+, standard library only).

- `kit/appcmd.py`: `kit app create` by GitHub's App manifest flow, and `kit host set-app` (release 2).

- `kit/audit.py`: the permission audit.

- `kit/autocmd.py`: `kit runner nightly/release-run/maintenance/sweep` and `kit stats`; one per-repo loop; each repo's nightly, release run and maintenance run with the kit its main pins, the sweep always with the installed launcher.

- `kit/automation.py`: stats, the opt-in auto-merge and its five conditions, door slips from trusted authors only (release 4).

- `kit/certs.py`: stores pass certificates.

- `kit/changelog_cmd.py`: `kit changelog add`.

- `kit/checks.py`: check levels instant / quick check / full check and the built-in checks; the overview check also runs `overview.layout_problems` on the area files a PR changes.

- `kit/cli.py`: entry: command registry, help from each command's own definition (and `argv_of`, a command line rebuilt from parsed args for a hand-over); no command ever shows a traceback.

- `kit/commands.py`: every `kit` command.

- `kit/dashboard.py`: dark page that polls `/status.json` (it shows its kit version; the service starts in the pinned kit and stops when the pin changes so its service manager restarts it): a strip of queue and host cards over side-by-side Open PRs and Logs panes with a draggable splitter; log tails read only the last 32 KB of each file; `kit dashboard` opens it in the browser, serving it first when needed; `--no-open` prints the address instead; it always prints the address, reading the service's bookmark with sudo when needed; `--print-url` prints only the address; `--remote` opens another machine's dashboard over an ssh tunnel or the tailnet; the service runs `--serve`. The release 4 repo view lives here too.

- `kit/doors.py`: door rows with their locked command, the Owner's yes read from the "kit: door requests" issue (release 3).

- `kit/friendly.py`: plain-English messages with the exact `sudo ...` command to run.

- `kit/generate.py`: generated files: changelog, backlog index, overview pointers, status line, AGENTS.md block; `fold_overview_notes` turns the docs/overview.d/ notes into each area's `fingerprint:` and `last-confirmed:` lines and deletes them, only when the Runner builds the merge (`fold_notes=True`); local runs keep a branch's notes.

- `kit/github.py`: real GitHub and a fake one for tests that sees everyone's comments like GitHub does; a kit box is the newest comment by the kit's own login whose body starts with its tag, so a comment quoting the tag is never taken for it.

- `kit/gitutil.py`: thin git wrappers; `path_hashes_now` hashes paths as the folder is now, also outside git (a scratch copy).

- `kit/guard.py`: agent worktrees only.

- `kit/host.py`: reads `/etc/kit/host`.

- `kit/hosts.py`: Runner host registry, one active host.

- `kit/hostsetup.py`: `kit host setup` for macOS, Linux and WSL2.

- `kit/install.py`: `kit install` (with `templates.py`).

- `kit/launcher.py`: the installed launcher: `kit host check`'s warning when it is not the kit the repos pin, and the checked install line an admin runs (none when the repos disagree).

- `kit/layout.py`: iOS layout rules, ported from 1.x (release 2).

- `kit/lockfile.py`: `kit.lock`: kit checksum and each host's public key.

- `kit/osusers.py`: the only place that looks up OS users, their homes and admin rights; `KIT_FAKE_OS_USERS` replaces the machine's answers in kit's own tests.

- `kit/overview.py`: code-overview freshness: `kit overview confirm` writes a per-branch note in docs/overview.d/; an area is fresh when a note or (older PRs) its own fingerprint line matches the PR head; the bullet layout check; `kit overview migrate` moves a branch made before notes onto them.

- `kit/pinchain.py`: which commit's `kit.lock` a host follows: the newest on main the gate let through (the merge a pass certificate names, with keys and Owner from the previous followed commit, or an Owner override), cached per repo.

- `kit/prcmd.py`: `kit pr` (`--feature` test-drives a feature the PR fixes or adds and names it in the Feature proof mark); writes this branch's overview note for each area whose text it edited.

- `kit/preflight.py`: habit marks, sign-off box.

- `kit/proofcmd.py`: `kit test-drive` (touched features by default, `--all` for every one), `kit verify`, `kit flaky`, `kit report tests`, `kit ios ...` (release 2).

- `kit/proofs.py`: feature and property rows, retry once, required or advisory, evidence collection and the PR comment (release 2); a PR runs and shows only the features it touches (a new or changed row, a changed proof script, or a changed helper beside it) or names in its Feature proof mark, while the nightly and release runs drive every feature and count toward graduation.

- `kit/queues.py`: machine-wide express / standard / heavy queues.

- `kit/review.py`: reviewer rows, fresh-session check, trust bound to command and version, last-line verdict, skip agreement notes, per-row timeout, merge rule (release 3).

- `kit/reviewcmd.py`: `kit door`, `kit peer-review` (release 3).

- `kit/roller.py`: rolls the changelog when it grows too big.

- `kit/rules.py`: forbid, restrict, also-update, no-skip over `git grep`.

- `kit/runas.py`: runs the full check as the runner user; `runas.shared_dir` makes folders under /tmp that the runner and reviewer users can read.

- `kit/runner.py`: the gate: hand-over to the kit `kit.lock` pins (poll, nightly, release run, maintenance, dashboard; not the sweep or the audit; checksum-checked), poll, supervise the full check as the runner user via `runas.py`, sign with `signer.py`, store `certs.py`, merge, auto-revert.

- `kit/scheduled.py`: nightly run, release run, maintenance bots; each opens a PR or a report and merges nothing (release 4).

- `kit/secretguard.py`: block and scrub secrets.

- `kit/settings.py`: parses `kit-settings`/`kit-todo`.

- `kit/signer.py`: signs certificates.

- `kit/templates.py`: starting files for `kit install`.

- `kit/upgrade.py`: `kit upgrade`.
