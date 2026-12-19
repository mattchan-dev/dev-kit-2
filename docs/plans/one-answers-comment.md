# One answers comment per push, and a link to the sign-off box

Approved by the Owner in the project thread ("Yes, both fixes", then "ya new comment per push, i just need link to sign off box").

## Goal

On PR #51 each `kit answer` posted its own comment; 49 of them buried the sign-off box. The Owner needs to reach the box in one click.

## Design

- `kit answer <id> "<answer>" [<id> "<answer>" ...]` checks every pair first (id shape, a reason after `defer:`), files the backlog items for defers, then posts one comment with one `kit answer <id>: <text>` line per pair. The comment ends with a `[Sign-off box](...)` link when the Gatekeeper's box exists (no link when no Gatekeeper login is set), so the newest comment leads to it.
- A new comment per call, never an edited one: GitHub notifications and timeline order stay, and `created_at` still tells answers apart from review rounds. `tofix.ANSWER` already reads many lines from one comment, and the reviewer's packet (`runner.agent_answers`) reads every line of every Agent comment, so neither changes.
- The Runner starts the PR body with one line, `**Owner:** [sign-off box](...)`, marked with `<!-- kit:sign-off-link -->`, each time it posts or refreshes the box, on the body as GitHub has it then, so an edit made during the check is kept. A link line found lower down moves back to the top. `kit pr` keeps that line on top when it rewrites the body, and reads the summary from the line under it.
- AGENTS.md guidance (generate.py) and the `kit watch` prompt tell the agent to answer all items of a push in one call.

## Limits

- Comments already on open PRs stay as they are; nothing hides or merges them.
- A second `kit answer` call on the same head posts a second comment.
