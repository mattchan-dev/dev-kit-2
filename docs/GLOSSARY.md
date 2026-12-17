# Glossary

The users' own words for features, alphabetical. Feature proofs are named with these words.

- **dashboard open anywhere**: `kit dashboard` always prints its full address with the token, reads it with sudo when the background service owns it, prints only the address with `--print-url`, and opens another machine's dashboard from the Mac with `--remote` (ssh tunnel) or `--remote --via-tailscale`.
- **dashboard split layout**: the dashboard shows Open PRs and Logs side by side with a divider you can drag (30% to 75%, double-click for 60%), remembers where you left it, and stacks the two on narrow screens.
- **fix proof**: a test the PR changed fails on main and passes on the PR, which shows the correction is caught by a check.
- **kit pr posts evidence**: after the Agent's `kit test-drive`, `kit pr` puts that proof on the PR: the files on an evidence ref in the Agent's fork, and one comment showing each proof's result, pictures and the last lines of its logs and output.
- **merge gate**: the Runner holds the merge while the Owner's To fix items or a trusted reviewer's blocker are not ticked.
- **review loop**: every problem on a PR goes back to the agent through one To fix list until it is fixed, answered or ticked by the Owner.
- **scripted marks**: the kit sets the preflight marks it can prove and writes them in the PR body; the agent marks only judgment habits.
