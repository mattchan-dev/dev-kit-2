# dev-kit 2.0

<!-- kit:badge -->
`kit: compliant`
<!-- /kit:badge -->

Kit helps coding agents follow project rules and show their work. For a feature change, the author writes or updates a **proof**. Kit runs that script locally with `kit test-drive`. The script exercises the feature and records evidence such as command output, screenshots, or simulation results.

[Walkthrough](docs/HOW_IT_WORKS.md) · [Set up Kit](#set-up-kit) · [Review loop](#how-it-fits-together)

<p align="center">
  <a href="docs/images/from-code-to-proof.webp"><img src="docs/images/from-code-to-proof.webp" width="680" alt="From Code to Proof. The author follows the project rules and writes a proof. Kit runs it locally. The Runner checks the pull request and a separate reviewer examines the evidence. A watcher can start a session to address open items. At the round limit the Owner decides."></a>
</p>

## How a change reaches main

One gate between coding agents and `main`: agents open PRs from their fork, a Runner host checks each PR as an unprivileged user, signs a pass certificate for the exact tree, and only the Gatekeeper App merges that tree after the Owner's yes, once the PR's To fix list has nothing that blocks the merge. Anything else that reaches `main` gets a revert PR. The kit sets every preflight mark it can prove (`kit marks`); the Runner writes those lines into the PR body on each poll and keeps the Owner's sign-off box current.

Review loop: the Runner keeps one To fix comment per PR with failed checks, reviewer findings and the Owner's own PR comments. The agent fixes and pushes, or answers an item with `kit answer`. By default, Kit hands any open items to the Owner after 12 rounds. Set `option review-rounds` in `kit-settings` to choose another limit. Existing settings still apply.

How the agent is woken: `kit pr --watch` waits for the Runner's results on the agent's commit. `kit watch` starts a new agent session when the list gets new items (a new push or a new Owner comment) and no session is on it, and `kit watch install` runs it every 2 minutes on the agent's always-on machine. A claim comment on the PR keeps a second host off it.

What holds the merge: the Owner's items, until the Owner ticks them. A trusted reviewer's blocker, until it is fixed, the Owner ticks it, or that reviewer accepts the agent's defer or won't-fix answer. Notes are fixed in the PR too: after a review with only notes the agent pushes once more to fix them, and notes on that push are not owed. The loop ends there unless that review finds a blocker or a should-fix, which are followed up as usual. Nothing is filed for later by itself; the agent files a note only when it belongs outside the PR. Where review is required, a tested reviewer must finish in a fresh session. The Owner can override a completed review for that head with a tick and an `owner-override: <reason>` comment.

`kit check` on an agent's machine reuses a check's pass on exactly the same code; `kit check --no-cache` or `cache=no` on a check row runs it fresh, and the Runner always runs every check.

A check row with `pick=trace` (this repo's tests row) runs only the tests tied to the edits since its last local pass (`--no-cache` does not turn picking off); `kit check --all-tests` runs them all, and the Runner runs every test. To turn it on in another project: [docs/setup/picked-tests.md](docs/setup/picked-tests.md).

## Set up Kit

Each project keeps its rules, proof scripts, and pinned Kit version. The author's machine runs the agent and optional watcher. One Runner host can check many projects using each project's chosen version.

<p align="center">
  <a href="docs/images/what-lives-where.webp"><img src="docs/images/what-lives-where.webp" width="680" alt="What Lives Where? The project contains the code, rules, tests, scripts, settings and pinned version. The author works in a local copy with an optional watcher. The host runs the launcher, scheduled checks and configured reviewer."></a>
</p>

- A new machine or project: [docs/setup/start-here.md](docs/setup/start-here.md). One line per role, for example a Runner host: `curl -fsSL https://github.com/<kit-org>/dev-kit-2/releases/latest/download/install.sh | sh -s -- --role host --repo <org>/<repo>` (start-here has the agent and project lines); then `kit setup status` shows what is left.
- A project by hand: `python3 kit.pyz install --dry-run`, then without `--dry-run`. `python3 kit.pyz --help` lists every command.
- GitHub org and Gatekeeper App: [docs/setup/github-app.md](docs/setup/github-app.md).
- Doors and peer review: [docs/setup/doors-and-review.md](docs/setup/doors-and-review.md).
- Scheduled runs, stats and auto-merge: [docs/setup/automation.md](docs/setup/automation.md).

Where things stand: [docs/STATUS.md](docs/STATUS.md).

## Writing a pull request

Kit puts `--description` under **ELI10** (explain it like I’m ten). Start with what changes for the reader. Use short sentences and everyday words. Explain the problem in a few sentences, who it affects and what they need to do. A concrete example often helps. Save implementation details for reviewers who need them.

```sh
kit pr --summary "Download receipts from your order history" \
  --description "Customers used to contact support for a receipt. They can now open a past order and select Download receipt, including for orders placed before this change." \
  --technical-details "The download uses the existing receipt service and checks that the order belongs to the signed-in customer."
```

The summary goes in the changelog. The explanation and optional technical details appear on the PR before the checks. Use `###` for subheadings inside either field. Kit treats `##` headings as separate sections. Later pushes keep both sections. Pass either flag again to revise that section, or use `--technical-details ""` to remove outdated details.

Use plain language. Under **Testing and evidence**, readers can open the author's published proof and the Runner's check results. If the Runner ran feature proofs, it links those too. Show the actual output or link to it for any other testing you mention.

### Show what changed

Choose evidence that would look different if the change failed. Run the project’s own check with `kit test-drive --feature "name"`. The project decides how to exercise the behavior and what to measure. No new proof type needs registering.

Write three lines in `$KIT_EVIDENCE_DIR/journey.txt` during the run. For example, a project that models motion could record this check.

```text
claim=Gravity changes height while horizontal speed stays constant.
action=Launch from 10 m with velocity (2,-1,0) m/s and record time and position every 0.5 s.
observed=All three samples matched within 0.001 m. Final position (2,-1,5.1) m.
```

Save the actual output alongside it in `observations.txt` or include a recording from the run. The script should check the result and fail on a mismatch. A model can export measurements as text while keeping its native files local. Here are the time and three coordinates for that example.

```text
0.0 0.000 0.000 10.000
0.5 1.000 -0.500 8.775
1.0 2.000 -1.000 5.100
```

Existing `UI`, `CLI` and `API` records still work. Put that label on the first line, the action on the second and the observed result below. CLI actions start with `$ ` and API requests look like `GET /status`. UI records need a screenshot or video. Reviewers check the claim regardless of format. For a visual change show the running product. For a call check the receiving side, including an audible signal to prove the recording works. Use the video’s audio or save the synthetic track as `recipient.wav`.

Kit checks media structure without decoding the recording. GIFs need a complete image with data. JPEGs need a frame and nonempty scans. WebM needs a complete video block containing a single frame. MP4 and MOV need a video track that points to samples inside the media data, either through a sample table or through movie fragments. The project checks playback or rendering and the reviewer inspects the result.

Use synthetic data. Identify simulated services. Review the evidence before posting. Kit scrubs text and publishes media without redaction. It checks files when the command finishes and again after Git applies ignore rules and filters. Kit writes its own summary directly so a rule like `*.json` cannot hide it.

Each feature can publish up to 256 records and media files, with 512 total per evidence commit. Kit reads only expected proof folders. If those folders contain more than 4,096 files and directories combined, Kit rejects the whole listing. Keep capture paths within 768 bytes including the feature folder, with at most 255 bytes per name. Use regular files. Added, missing, changed, linked, unreadable or over-limit captures require a fresh run of that feature.

For a new row, the Runner checks the evidence ref on the PR fork. It reads up to 8 KiB for the ref and 6 MiB for the tree listing. It requests only the selected files that fit the limits, without fetching commit history. An unavailable or truncated listing leaves the row skipped. Duplicate results for a feature cannot earn credit. Reviewers get the verified records in `author/` and `runner/`. Kit checks each folder against the command’s original snapshot. If a measurement changed, the review packet flags the affected feature and omits its files and excerpts. If copying a source fails, Kit flags it as unavailable and leaves its files out. A reviewer who cannot verify a required claim flags it for human review.

A passing command keeps its result. A missing feature proof stays skipped for Owner sign-off. For documentation, check the guidance. For a test change, show what failure it catches. If no feature ran, explain that on the PR. Property and formal model checks keep their own rules.

## Dashboard

The live dashboard shows the queues, the host and open PRs. Each command prints the full address with its token on its own line, ready to copy.

```bash
kit dashboard                                    # open this machine's dashboard (starts it if nothing serves yet)
kit dashboard --print-url                        # print only the address; uses sudo when the background service owns it
kit dashboard --remote you@thinkpad              # from the Mac: open the ThinkPad's dashboard through an ssh tunnel on port 8766
kit dashboard --remote you@thinkpad --remote-kit "python3 /usr/local/lib/kit/kit.pyz"   # when kit is not on the remote PATH
kit dashboard --remote you@thinkpad --via-tailscale                                     # use the tailnet https address, no tunnel
```

`--via-tailscale` needs `tailscale serve --bg 8765` run once on the remote machine. Stop a tunnel with `pkill -f "ssh -f -N .*-L 8766:"`.

## Code overview

`docs/overview/` holds one file per code area, with one bullet per covered file. Agents never edit an area's `fingerprint:` or `last-confirmed:` lines: `kit overview confirm <area>` writes a note in `docs/overview.d/` for the branch, and the Runner turns the notes into those lines when it builds the merge, so open PRs do not conflict with each other. One bullet per file, with a blank line between bullets, lets git merge two PRs that describe different files; the cost is that an area reads as a file list, so how the parts work together goes in the paragraph above the bullets. A branch made before notes moves onto them once with `kit overview migrate`.

## How it fits together

The code layout (src, tests, scripts and how kit.pyz is built) is in `docs/overview/`. A PR goes through this loop:

```mermaid
flowchart TD
    agent[Agent: kit pr] --> build[Runner: build the merge]
    build --> check[Runner: full check, certificate and review]
    check --> tofix[To fix list]
    tofix -- items open --> agent
    tofix -- round limit reached --> owner
    tofix -- nothing open --> owner[Owner approval and sign-off]
    tofix -- eligible for auto-merge --> auto[Trusted review approval and automatic checks]
    owner --> merge[Poll or merge-ready: verify the gate and merge]
    auto --> merge
```

After [one-time enrollment](docs/setup/doors-and-review.md#one-approval-for-enrolled-projects), the Owner can approve the release and its exact upgrades together. The existing release-tag door remains available for manual adoption.

```mermaid
flowchart TD
    prepare[Agent runs kit release] --> yes[Owner approves one build and destination list]
    yes --> tag[Gatekeeper tags the certified commit]
    tag --> build[GitHub rebuilds and verifies the checksum]
    build --> pins[Gatekeeper opens one pin PR per enrolled repository]
    pins --> gate{All signed checks and reviews passed?}
    gate -->|No| wait[Report the blocked PR and keep current launchers]
    gate -->|Yes, all merged| hosts[Each enrolled host verifies pins and updates its launcher and jobs]
```

On a Runner host the kit runs like this:

```mermaid
flowchart LR
    pyz[kit.pyz + kit.lock in each project] -->|certified pin, checksum-checked| pinned[pinned kit: poll, merge-ready, nightly, release run, maintenance, dashboard]
    pyz -.->|sudo kit host update-launcher: copy from the poll's clone| launcher[launcher: sweep, audit]
    launcher -->|hands over| pinned
```

On a Runner host, `/usr/local/lib/kit/kit.pyz` is a launcher. The poll, merge-ready, nightly, release run, maintenance and dashboard hand over to the kit each project's `kit.lock` pins on the newest commit the gate let through, so a new release needs no install there. A kit from before that rule is not handed over to. The sweep and the audit run the launcher itself, and `kit host check` says when to update it ([docs/setup/automation.md](docs/setup/automation.md)).
