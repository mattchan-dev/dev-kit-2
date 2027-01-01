# One approval for a Kit release

## What the Owner sees

An Agent runs `kit release` from the clean certified source. The request in the existing release issue shows the exact source commit, next tag, SHA-256 from two matching builds, repositories and hosts. The Owner can check those details before replying once from the configured GitHub account. A yes to the old release door does not authorize upgrades. Changing any of the displayed inputs needs a new decision.

For example, if four repositories pass and the fifth has a failed check, the four good pins can merge. Both hosts stay on their current launcher. The report names the fifth repository and links to the failure. Retrying after the fix reuses the existing release and successful pins.

## Boundaries

1. Use the existing release door, Gatekeeper tag creation and GitHub publication job. Bind the rollout to the full approved manifest and match the published bytes against its digest. Reject stale tips, unsigned candidates, edits to the approval, unregistered targets and superseded releases.
2. Each eligible repository opts in on its protected target. Use a dedicated Gatekeeper branch and PR. Only the exact release binary, corresponding version and digest in kit.lock, and the Runner’s regenerated AGENTS.md and docs/STATUS.md sections may change. Reject extra paths, mode changes, changed keys, ambiguous duplicates and an altered candidate. Check both PR head and generated merge tree. No ordinary PR can borrow a release approval.
3. Retain the existing full check, reviewer requirements, unresolved findings, exact head and base certificate, secret scan, merge lock and fast-forward push. An Owner rejection stops automatic progress. A release cannot authorize a general waiver, trust a reviewer or change repository policy.
4. Both hosts wait for every certified pin. An administrator enrolls each host once. A fixed, root-owned updater with no caller-supplied command or destination verifies the approved scope and artifact before atomic replacement. Only the bootstrap's own predefined job setup may run with privilege. New privileged behavior requires administrator review. Never run a downloaded setup script as root.
5. Use the existing issue, tags, PRs, certificates and host receipts to resume. Report actual state per target. A missing receipt, failed job or unreachable host cannot mean completion. Keep the manual rollback and repair routes. A rollback must not trigger automatic reapplication.

## Adoption and proof

Release 14 still uses the existing one-way door after this PR merges. Each initial repository enrollment and each host bootstrap needs its existing Owner or administrator approval. Until then the defaults stay manual.

Exercise the path with fake GitHub, signed local repositories and temporary host fixtures. Include an altered approval, failed publication, moved target, duplicate run, restart after partial success, changed artifact, unrelated file, missing certificate, blocked review, failed setup and unauthorized host. No live tag, installation, privileged command or paid reviewer is part of the proof.

## Proposed recovery model

Model two approvals, one moving source tip, five independent pin states and two host receipts. Allow a crash between each GitHub write and the next observation. Explore reordered polls, failed jobs and retries. Assert that only the approved tag can be recovered, a stale request cannot hide it, each project takes only its approved bytes after review, and neither host reports success before all five pins and its own jobs verify. Check that retries reach both healthy hosts once failures clear. The PR lifecycle model covers individual merges only.


## Adding a project on existing computers

Keep the initial administrator-approved list on each computer. Extend it with one registration per new project. The new project names its release source and trusts the selected signing key. No existing repository needs a policy change. A project’s registration permits future release requests only.

Use the existing issue and frozen updater. The Agent names a project, main commit and primary Runner. Gatekeeper checks its pin, signers, identities and permissions. One Owner reply covers this registration and any specific access warning. Each administrator-enabled computer verifies the decision independently before adding one local row. Wait for matching reports from all computers before proposing the next exact release.

Prove this with five existing projects and a sixth in disposable repositories. Check an offline host, changed permissions, a moved main, edited messages and duplicate runs. Verify no existing branch or PR changes, no prior authorization expands, and no repository code runs with administrator privileges.

Model enrollment separately from merging. For two proposals and two computers, replay either approval order, missing or edited messages, old replies repeated after completion, and interruptions between writing a local entry and reporting it. A later intent supersedes unanswered questions. Once the Owner replies with the exact block including required audit text, both computers ignore any competing request posted before registration finishes. A standby needs the primary’s report for this decision. Until all reports agree, no expanded release request can proceed. Retry each interrupted step and check that each computer registers once.
