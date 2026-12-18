# tests

covers: tests/
fingerprint: tests/=21232d18827afa2cad569612ff83286d3092840d
last-confirmed: fix-proof-only-changed-features

Run them with `python3 -m unittest discover -s tests`. Most tests drive the real kit.pyz in a sandbox; small unit cases (such as `LayoutTest`, `FoldTest` and `NotesPropertyTest` in `test_overview_notes.py`) import `kit` directly.

- `harness.py`: builds a sandbox per test: a fake GitHub (bare repos with a pre-receive hook that plays the ruleset and write access), the Owner's and the Agent's clones, and one or two Runner host configs with their own signing keys. The sandbox host config names users no real account has and the sandbox's kit gets none of the outer run's `KIT_*` variables, so the suite gives the same result when the Runner's own user runs it; a test that needs OS users or admin rights takes them from `harness.fake_os_users` (only those users exist, admin only when asked), so it passes the same on the Mac, the ThinkPad, CI and cloud sessions; tests that need `sudo -n -u nobody` fail on GitHub Actions and are reported as skipped where that user has no sudo (`require_sudo_nobody`).

- `layout_cases.py`: the ported iOS layout cases used by `test_layout.py`.

- `proofs/dashboard_open_anywhere.py`: the `dashboard open anywhere` feature proof, using the fakes in `proofs/remote_fakes.py`.

- `proofs/dashboard_split.py`: the `dashboard split layout` feature proof: it serves the dashboard with `--no-open` and drives it in headless Chrome (over `--remote-debugging-pipe`, standard library only) at 1440 and 800 px, saving screenshots to `KIT_EVIDENCE_DIR`; it needs Chrome on the machine that runs it and adds `--no-sandbox` as root.

- `proofs/overview_merges_cleanly.py`: the `overview merges cleanly` feature proof: runs the two-PR scenario of `test_overview_notes.py` on a sandbox and saves the Runner's poll log, status comments and the resulting fingerprint lines to `KIT_EVIDENCE_DIR`.

- `proofs/remote_fakes.py`: fake ssh, sudo, tailscale and browser for `test_dashboard_remote.py` and the `dashboard open anywhere` proof.

- `test_app.py`: the App manifest flow against a fake GitHub.

- `test_automation.py`: release 4's "done when" (scheduled runs merge nothing; auto-merge conditions, opt-in, outsider door lines ignored, the merge gate) and the repo view, plus the state.json lock (no lost updates).

- `test_certified_pin.py`: hosts follow only a kit the gate let through: an uncertified matching kit.pyz/kit.lock pair is not followed (and the log says so), a certified pin change and an Owner override are, a certified merge on an uncertified pin does not adopt it, a swapped host key cannot vouch, the followed commit is cached.

- `test_comment_upsert.py`: checks that an Agent comment quoting the sign-off tag gets no new box per poll, the box matching rules against a stubbed real GitHub, and the dedupe script's selection.

- `test_dashboard.py`: renders the dashboard cards and the split layout, checks the 150-line log tails (reading only the last 32 KB of a big log) and that `--no-open` never starts a browser (a fake `BROWSER` script leaves a marker), and drives a live one.

- `test_dashboard_remote.py`: covers the sudo fallback, `--print-url`, `--remote` and `--via-tailscale` with the fakes in `proofs/remote_fakes.py`.

- `test_doors_review.py`: release 3's "done when" (doors, authoring-session review rejected, hung reviewer, skip agreement).

- `test_errors.py`: runs every command where it cannot work (no repo, unreadable host config, another user's files, a taken dashboard port) and fails on any Python traceback; it also covers the error layer (scrubbed messages, last-error.log, a kit bug's trace on a non-terminal stderr, the gatekeeper-only retry hint).

- `test_gate.py`: release 1's "done when" tests.

- `test_help.py`: the help-text rule.

- `test_hosts.py`: the two-host switch.

- `test_hostsetup.py`: host setup.

- `test_install.py`: installing on an existing repo.

- `test_layout.py`: the ported layout cases.

- `test_osusers.py`: fails if any module asks the machine for OS users directly.

- `test_overview_notes.py`: overview notes: two PRs that both change the code and the overview both merge with no new push, a PR without a note fails, a stale note fails until the author confirms again, a branch holding a fresh note passes the local quick-check and keeps its note, a note for a missing area fails, a legacy fresh fingerprint line still passes, `kit overview migrate` moves a conflicting legacy branch onto notes writes no note for an area the branch never confirmed and saves text edits it cannot fold, the Runner checks the layout of area text the PR changed; the bullet layout check (including this repo's own area files) and the fold step, in and outside git, against the real tree hash; round-trip property cases for fingerprint values, note names and a repeated fold.

- `test_pinned_kit.py`: the scheduled jobs (but the sweep and the audit) and the dashboard service run with the kit main pins, up or down, with no install; a checksum mismatch refuses (the dashboard keeps serving its own kit); the dashboard exits 75 on a new pin and its service restarts on any exit; several repos where some hand over and some fail; the install line run for real (fresh folder, checksum before and after; generated kit.lock values never run as shell); a hand-over to a kit built from the commit before this change; the pin watcher survives an error; every command's line (and every kind of option) rebuilt from its parsed args parses back the same; the sweep and the audit never follow a pin; a changed cached judge is written again, and many writers at once never leave a partial one.

- `test_pr_body_login.py`: the PR body shows plain marks the preflight check still reads, and the Agent's login comes from its own token.

- `test_proof_safety.py`: release 2 review fixes: multi-line secrets scrubbed whole, safe evidence files only, capped proof history, a failed evidence push keeps the verdict.

- `test_proof_scope.py`: which proofs a PR runs: only touched features (path spellings, `-m` modules, helpers beside a proof, property rows, round-trip cases over path spellings); an untouched required feature is skipped on the PR and caught by the nightly run; a named feature runs, an unknown name fails, an applied mark naming nothing fails preflight, `kit pr --feature`, a row main changed after the branch point, scheduled runs counted once per commit; new rows named, not run; `kit test-drive --all`; the release run drives every feature and counts toward graduation.

- `test_proofs.py`: release 2's "done when" (planted bug in a required feature) and the proof rules.

- `test_review_hardening.py`: release 3's unit cases (yes rules, verdict parser, trust, process-group timeout, both-way host check, Agent token, /tmp drop folders, launchd log path).

- `test_rules.py`: small rule cases.
