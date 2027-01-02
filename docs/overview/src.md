# src

covers: src/
fingerprint: src/=c25989d915fef27c252e4842b8a58a0e06d64c79
last-confirmed: fix-verified-evidence-reports

The kit itself, one package `src/kit`, shipped as one file `kit.pyz` (Python 3.8+, standard library only: the Runner's full check runs the tests on its hosts' 3.8; releases test and build on 3.9).

- `kit/appaccess.py`: checks GitHub App scope and main protection. Unverified access blocks automatic clearance.

- `kit/appcmd.py`: `kit app create` by GitHub's App manifest flow, then it waits for the install, finds the installation id as the App itself and fills the host's `github` row; `kit host set-app` (release 2).

- `kit/audit.py`: the permission audit.

- `kit/autocmd.py`: `kit runner merge-ready/nightly/release-run/maintenance/sweep` and `kit stats`; one per-repo loop; each repo's merge-ready, nightly, release run and maintenance run with the kit its main pins on the newest commit the gate let through, the sweep always with the installed launcher.

- `kit/automation.py`: stats, the opt-in auto-merge and its five conditions, door slips from trusted authors only (release 4).

- `kit/certs.py`: stores pass certificates.

- `kit/changelog_cmd.py`: `kit changelog add`.

- `kit/checkcache.py`: `kit check` on an agent's machine reuses a project check's pass on the exact same working tree, kit, tools, tool variables and settings (git-ignored files are not part of the key); never for the Runner, CI, failures or the host's configured Runner users.

- `kit/checks.py`: check levels instant / quick check / full check and the built-in checks; a quick check on the agent's machine hands a `pick=trace` row to `picktests`; the overview check also runs `overview.layout_problems` on the area files a PR changes.

- `kit/cli.py`: entry: command registry, help from each command's own definition (and `argv_of`, a command line rebuilt from parsed args for a hand-over); no command ever shows a traceback.

- `kit/commands.py`: every `kit` command; `kit answer` takes several id and answer pairs, checks them all first, and posts one comment ending with a link to the sign-off box.

- `kit/dashboard.py`: the dark dashboard page, which polls `/status.json`. It shows its kit version; the service starts in the pinned kit and stops when the pin changes, so its service manager restarts it. A strip of queue and host cards sits over side-by-side Open PRs and Logs panes with a draggable splitter. The host card says which Runner host last polled and how long ago: red past five poll intervals, with what to check, and warnings for a poll from a host that is not the active one or a poll time ahead of this clock. Each repo row shows its own poll age and the last poll's checked and merged PRs as counts; a PR that does not merge onto main is counted and shown as needing an update from main, not as failed. On a standby host each repo says the host is not the active Runner: when the status came from the active host's poll (fetched by the standby poll) it names that host and shows its poll age; when it is this host's own old status it says how old it is and which host is active. Both read `updated` and `last_poll.host` from refs/kit/status. Host health (`xcrun simctl`, swap) is looked up in a background thread when `--serve` starts and every 15 s after (a failed lookup shows its error on the card), so `/status.json` answers at once and the card says checking until the first lookup finishes. Log tails read only the last 32 KB of each file and never show the partial line that cut leaves. `kit dashboard` opens it in the browser, serving it first when needed, and always prints the address (reading the service's bookmark with sudo when needed); `--no-open` only prints it, `--print-url` prints only the address, `--remote` opens another machine's dashboard over an ssh tunnel or the tailnet, and the service runs `--serve`. The release 4 repo view lives here too. The repo row also shows PASS or FAIL, tool version and any problem from the last advisory readiness poll.

- `kit/doors.py`: door rows, one-way or two-way (old word ask-first), with their locked command; the Owner's yes read from the "kit: door requests" issue; which release-tag requests the Gatekeeper may honour (release 3).

- `kit/enrollment.py`: checks a project against existing Runner identities, release and signer keys. The release issue carries one enrollment decision and one registration report per computer.

- `kit/features.py`: the optional features in one table (what each does, whether it fits this repo, the kit-settings line that turns it on) and the tour `kit install` ends with and `kit setup features` repeats. The tour and starter file share the Runner’s default review limit.

- `kit/fixproof.py`: habit 2's fix proof: the PR's changed test files run on main's code and on the PR.

- `kit/friendly.py`: plain-English messages with the exact `sudo ...` command to run.

- `kit/generate.py`: generated files: changelog, backlog index, overview pointers, status line, AGENTS.md block; `fold_overview_notes` turns the docs/overview.d/ notes into each area's `fingerprint:` and `last-confirmed:` lines and deletes them, only when the Runner builds the merge (`fold_notes=True`); local runs keep a branch's notes.

- `kit/github.py`: real GitHub and a fake one for tests that sees everyone's comments like GitHub does; a kit box is the newest comment by the kit's own login whose body starts with its tag, so a comment quoting the tag is never taken for it. It also signs the Gatekeeper App's short-lived JWT (`app_jwt`, with openssl) and finds the Agent's token: `KIT_AGENT_GITHUB_TOKEN`, else the saved token file (`~/.config/kit/agent-token`), which counts only when this user owns it and nobody else can read it; a file that fails that stops the command instead of falling back to the `gh` login. GitHub’s stable Bot ID identifies self-edits when REST and GraphQL spell the login differently. If a private fork is hidden, reviewers can inspect an exact, verified author snapshot through the project repository. A new feature still needs the fork ref to earn credit.

- `kit/gitutil.py`: thin git wrappers, the only place the kit starts git apart from the Runner user's own fetch in `kit/runas.py` (`run`, `run_bytes` with optional private errors, and `private_lines` for streaming patches or bounded NUL-separated tree entries without showing private output on failure); `as_user` runs every git command in a block as another user (`sudo -n -u`), and `as_caller` steps out of it for a git command on the caller's own scratch files; inside `as_user` an exit of 1 with a message is an error, since that is how `sudo` reports that it did not run git; `working_tree_hash` hashes the working tree through a private temporary index (the overview check and the check cache share it); `path_hashes_now` hashes paths as the folder is now, also outside git (a scratch copy).

- `kit/guard.py`: agent worktrees only.

- `kit/host.py`: reads `/etc/kit/host`.

- `kit/hosts.py`: Runner host registry, one active host.

- `kit/hostsetup.py`: `kit host setup` for macOS, Linux and WSL2; `--with-agent` adds the agent OS user; on WSL2 it writes the Windows side as one PowerShell script.

- `kit/install.py`: `kit install` (with `templates.py` for starting files and `migrate.py` for what the repo already has); kit-todo lists violations as they stand after the install, and a pytest row is added only for real Python tests; `--quick-check runner` leaves the GitHub workflow out.

- `kit/installer.py`: install.sh, made per release with its version and sha256 inside: checks the tools and Python 3.8+ (Ubuntu 20.04's, which the Runner hosts run), installs the checked kit.pyz when there is no launcher, adds a `kit` command and starts `kit setup` (an existing launcher too old for `kit setup` gets the update line instead).

- `kit/launcher.py`: the installed launcher: the line `kit host check` always prints (which kit it is, what the repos pin, how old that is), its warning when it is not the kit the repos pin, `kit host update-launcher`'s source (the pinned kit.pyz from the poll's own clone, under the same rules as the install line; an admin reads the state clones as the gatekeeper that owns them, through `gitutil.as_user`) and its install (fresh file, checksum, then a move), and the by-hand curl line (none when the repos disagree).

- `kit/layout.py`: iOS layout rules, ported from 1.x (release 2).

- `kit/lockfile.py`: `kit.lock`: kit checksum and each host's public key.

- `kit/marks.py`: computes the facts shown by `kit marks`, `kit pr` and the Runner. It keeps named features, properties and models distinct across revisions. It suggests useful checks and asks about added prose rules. The Runner checks posted evidence for new feature rows.

- `kit/migrate.py`: what `kit install` does with content that is already there: tickets, the backlog table, a hand-written overview, an undated changelog and 1.x settings files move, relative links follow, and the rest is named in the notes; it holds the `Plan` that the dry run and the real run share.

- `kit/movie.py`: checks that an MP4 or MOV video track points to complete samples in media data. Supports ordinary sample tables and fragmented recordings.

- `kit/nocomments.py`: checks added code comments by default. It allows tool pragmas and respects an explicit `option no-comments off` on the target.

- `kit/osusers.py`: the only place that looks up OS users, their homes and admin rights; `KIT_FAKE_OS_USERS` replaces the machine's answers in kit's own tests, and kit refuses that file unless the user running kit owns it and nobody else can write it; every fake user record is checked when the file is read and needs a whole-number uid and gid and a home.

- `kit/overview.py`: code-overview freshness: `kit overview confirm` writes a per-branch note in docs/overview.d/; an area is fresh when a note or (older PRs) its own fingerprint line matches the PR head; the bullet layout check; `kit overview migrate` moves a branch made before notes onto them.

- `kit/picktests.py`: picked tests for a `pick=trace` check row on the agent's machine. `kit check` runs the test command with the trace hook first on PYTHONPATH and keeps a per-test map in the check cache folder of what each test ran, loaded, read and listed; the next run diffs the working tree against the map's last pass and runs only the tests tied to the edits, plus failed and not fully traced tests. Anything unsure runs every test; a picked pass is never cached; the Runner, CI and the scheduler never pick. The limits are in the module docstring and `docs/plans/picked-tests.md`.

- `kit/pinchain.py`: which commit's `kit.lock` a host follows: the newest on main the gate let through (the merge a pass certificate names, with keys and Owner from the previous followed commit, or an Owner override), cached per repo; a cache that is not a JSON object starts over.

- `kit/prcmd.py`: opens and updates PRs. The first line of `--summary` supplies the changelog entry and default title. Without a summary, a new PR takes the first commit's title. Only `--title` renames an open PR. Testing and evidence links to the author's published output and the Runner's comments for the current head and base. The sign-off link stays above the summary, ELI10 section from `--description` and optional `--technical-details`. Updates retain omitted sections. The Agent must have a commit first and creates changelog and overview commits under its own name. All PRs use `open_or_update`, which checks the preflight list for automated PRs. An upgrade can change only kit.pyz and kit.lock plus the changelog. The `--feature` flag runs the named proof and adds its mark. A fresh `kit test-drive` supplies the evidence ref on the fork and one `kit:author-evidence` comment.

- `kit/preflight.py`: pending checks, results, exceptions and the full one-way checklist. The sign-off box shows unresolved findings from `tofix.py`, replies and Runner evidence above the existing controls. Only the original sign-off items affect approval.

- `kit/proofcmd.py`: `kit test-drive` (touched features by default, `--all` for every one), `kit verify`, `kit flaky`, `kit report tests`, `kit report hotspots`, `kit ios ...` (release 2).

- `kit/proofs.py`: matches each completed feature to its claim and recorded observations or its existing interface record and media. GIF, JPEG and WebM checks follow frame, scan and block boundaries. A rejected capture invalidates that feature’s snapshot. The Runner checks the original fork for new feature credit. If it cannot read a private fork, the mark directs the Owner to check the evidence or access. A review copy earns no credit. Handles feature, property and model rows, retry once, required or advisory, evidence collection, the PR comment with text evidence shown as its last lines, and `publish_evidence`: the one step that writes `refs/kit/evidence/pr-<n>` for the Runner and for `kit pr` (release 2); a PR runs and shows only the features it touches (a new or changed row, a changed proof script, or a changed helper beside it) or names in its Feature proof mark, while the nightly and release runs drive every feature and count toward graduation. The reviewer gets author captures checked against the PR’s commands and Runner captures checked against the target’s commands. Only new features use the author’s run for credit.

- `kit/queues.py`: machine-wide express / standard / heavy queues; standard and heavy slots are sized per host (cores, else the host config's `queue <name> slots=N` row, else `KIT_QUEUE_<NAME>_SLOTS`). A run's status record is left out once its pid is gone, or when `ps` says the process holding that pid started after the record was written (the run died and the pid came back).

- `kit/releasehost.py`: verifies enrollment, pins, installation and scheduled jobs. On a Mac it checks the live dashboard and accepts a pin change restart after a stable handover. The scheduled updater receives one JSON object over a private file descriptor and ignores console output.

- `kit/review.py`: reviewer rows, required completion by a tested tool even for advisory reviews, fresh-session check, trust bound to command and version, last-line verdict, skip agreement notes, `ACCEPT:`/`REJECT:` answers to the agent's defer and won't-fix answers, per-row timeout, merge rule with `option owner-only-review-tools` trusted tools for owner-only files (default 1), where a tool's `changes` verdict turns into approval once every blocker that tool raised is cleared (release 3); `option review-guide <path>` checks (a plain repo path; the file exists and no part of its path is a symlink, from the settings check) and the packet's `guide.md` with the prompt lines that name it. Reviewers group related examples. Follow-ups include the full PR and a separate changes.patch when the Runner can compare with the last review. The prompt asks the reviewer to check that a new feature row's proof really exercises the feature. `skip-review in=` rows: a PR whose every changed file (kit bookkeeping left out, owner-only files and the review guide never) is in scope gets no review, the review gate does not hold it and the sign-off box says so (`review_skip`, `render_skipped`, `skipped_sign_off_line`). The guide main names is owner-only (`always_reviewed`). The live test (`test_tool`) keeps the detected version after a probe timeout; it also asks the tool to fetch an address `NetworkProbe` listens on, and fails when a request arrives. Advisory readiness records use a configuration key and the detected version, share the current attempt across equivalent rows on one host, re-probe when the observed version changes (including rollback), and never confer trusted approval. A failed attempt stays cached until a changed command/version or explicit manual retry. Manual outcomes are also kept per configuration, with the legacy name entry retained for older Kit releases and pre-upgrade name-only results preserved by their original command hash; the latest matching outcome wins. Cache reads reject malformed records and excessively nested JSON rather than letting them abort unrelated polls. The cache writes under a file lock. Before any automatic advisory probe (including a version re-test), reserve a failed/incomplete result; a broken write lock or unreadable cache starts no probe, and a failed result write cannot cause repeated calls. Writes preserve existing records on read errors; host cache generations order reservations and manual retries independently of clock changes. An older Kit's name-only write invalidates earlier certificates for the same reviewer name (its single slot may have overwritten a failed test of another command). The cache preserves that generation across later writes, without touching other names. A superseded probe does not return its own stale PASS; a version change during a probe reports failure for the reserved version.

- `kit/reviewcmd.py`: `kit door`, `kit peer-review` (release 3); `--test` prints what the network probe saw and records its outcome for that configuration.

- `kit/roller.py`: rolls the changelog when it grows too big.

- `kit/rollout.py`: binds one release approval to a build and its exact pin PRs. Automatic upgrade PRs show how to reproduce the matching SHA-256 for the download, committed archive and lock file. On these PRs, answers to advisory blockers and should-fix items can trigger a focused review because every reviewer must approve.

- `kit/rules.py`: forbid, restrict, also-update, no-skip over `git grep`; `TOOL_PRAGMA` names the type-checker, linter and build pragmas that the comment check does not count.

- `kit/runas.py`: runs the full check as the runner user, with `KIT_CPUS` set to its share of the cores; `runas.shared_dir` makes folders under /tmp that the runner and reviewer users can read.

- `kit/runner.py`: keeps each reviewer’s checked cases and bounded resolution notes with its existing PR results. It builds review folders and their indexes from verified author and Runner snapshots. It supplies those notes only for comparable reviews and can restore a missing comment without another reviewer call. Reviewers get the checked revision’s preflight results in memory. After review the Runner refreshes the latest PR text with the verdict. It checks the live target branch before publishing a review or linking results because the PR’s base commit can lag. The gate handles hand-over to the kit `kit.lock` pins on the newest commit the gate let through (one hand-over at most, run as a child so `--all` reaches every repo; poll, merge-ready, nightly, release run, maintenance, dashboard; not the sweep or the audit; checksum-checked), poll (each PR checked in its own `runner poll --pr N` process, as many at once as heavy slots; the shared clone's git writes go one at a time under `Workspace.git_lock`; a standby host only fetches the active host's refs/kit/status), release tags after the Owner's yes for the release-tag door, limit the PR full check to one hour as the runner user via `runas.py`, share the PR lock and merge gate between the poll and the two-minute merge job, sign with `signer.py`, store `certs.py`, peer review (full reviews get the Agent’s `kit answer` lines even if the To fix comment is missing. Comparable follow-ups get replies to that reviewer’s open findings and open Owner requests. Kit supplies the project's review guide read from the target tip, never the PR head, or a note on the review comment when it is missing there; again on the same head after defer or won't-fix answers; a re-test when a trusted tool's version changed; the first head whose review had only notes kept as the PR's tidy-up round, `tidy_head`), the Owner's per-head peer review override line, the sign-off box and the link to it atop the PR body, merge, auto-revert. Even a poll with no open PR checks explicitly advisory, versioned reviewer rows on the certified target as the active isolated Runner and publishes readiness in the existing status ref; it reuses cached host results before reviewing PRs. Readiness setup and cache errors become a visible FAIL without stopping unrelated checks or release processing.

- `kit/scheduled.py`: runs the full nightly suite when inputs change or a week passes. Failure reports lead with the failed proofs. Handles daily guide decisions, release runs and maintenance bots.

- `kit/secretguard.py`: blocks and scrubs secrets. Scans check filenames separately and read changes one line at a time from the original Git history, even when local settings would hide text. A failed Git command stops the scan.

- `kit/settings.py`: parses `kit-settings`/`kit-todo`.

- `kit/setupcmd.py`: `kit setup status` (each piece on this machine, its repos and GitHub: ok, missing or unknown, with the next command), `kit setup` (first it checks that the org and the Agent's account exist and says how to make them, then the steps for a host, agent or project, each run after a yes), `kit setup features`, `kit agent setup` (token saved 600, fork, one main clone with upstream and a credential helper that reads the token file), `kit lock add-host`, `kit host join` (the host key PR from a worktree beside the Agent's main clone), `kit reviewer setup`, `kit app add-key` and `kit github protect` (rulesets only ever gain: the App on bypass, quick-check required, `main` covered; nothing changes when a ruleset or its bypass list cannot be read; its checks on a ref pattern share one reading, `pattern_shape`, with `*` inside one path part, and the plan stops when GitHub does not name the default branch).

- `kit/signer.py`: signs certificates.

- `kit/sweep.py`: the hotspots report over all of the code: parsers, text round trips and state machines (Python by `ast`, other languages by name), and which `property` row (or, for a state machine, `model` row) covers each.

- `kit/templates.py`: starting files for `kit install`.

- `kit/tofix.py`: the To fix list (and `parse_line`, which reads only the parts of a list line the kit writes; `open_ids`, the items still owed, a rejected one with a short hash of its answer and reason so each new rejection wakes the agent again; `settling_pairs`, the defer and won't-fix answers to counting reviews that key a re-review (from the items plus ids the stored reviews already saw answered, never the rendered list); reviewer ACCEPT/REJECT of defer and won't-fix answers, each only for the answer that review saw and from the tool that raised the item, after `option answer-quiet-seconds`, a rejected answer kept on the line; `blockers_cleared`, per tool; the Owner's `owner-override:` reason posted after the Runner first saw the head; notes owed until the PR's tidy-up push: `only_notes` finds the round whose review had only notes, `spare_reason` says why notes are not owed on a head (a later head than that round, the round limit, a PR the Agent did not write), and a spare note reads back from its `not owed:` suffix; nothing keeps a note after the merge): failed checks, tagged reviewer findings and the Owner's comments, the agent's answers, the Owner's ticks, the round limit, the merge gate; reviewer items stay while a new head has no review (its check failed). The Owner's `request-review` comment (`review_requested`) is not an item; it gives a PR `skip-review` would exempt the usual review (`runner.with_review_request`).

- `kit/trace_hook.py`: the picked-tests trace hook, copied into the hook folder as `kit_trace.py` and loaded by every traced Python: it records the functions a test ran, the files it opened, the files named on the command line of a process it started, and the folders it listed (not those the import system or traceback code lists), writes them when the process exits, execs, forks or gets SIGTERM, leaves a marker for a process that never does, and flags a Python child (also through `sh` or `env`) whose environment would not load it.

- `kit/trace_site.py`: the `sitecustomize.py` copied beside the hook, which starts it in every traced Python.

- `kit/upgrade.py`: `kit upgrade`; `release_lines` gives `kit pr` the body lines for a branch that changes the kit (the checksum and version it read from kit.pyz, whether they match kit.lock, and where the published checksum is).

- `kit/watch.py`: `kit pr --watch` and the scheduled `kit watch`: it reads only the Gatekeeper's To fix comment, uses Codex by default in new setup (Claude and custom commands remain options), starts one agent session per new set of open items (a new head or a new Owner comment), skips a PR with a live session, a live watch or another host's fresh claim, caps sessions at once; `kit watch session` runs one in a worktree of the PR's branch with the PR in its environment, a claim comment (open ids in words, a rejected answer marked), a time limit and a log; `kit watch install` writes the systemd user timer or launchd agent (on Linux it finds the user bus, turns linger on when it may, and otherwise stops with the admin's command; a failed systemctl stops the install); `kit watch status`.
