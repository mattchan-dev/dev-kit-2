# Glossary

The users' own words for features, alphabetical. Feature proofs are named with these words.

- **dashboard open anywhere**: `kit dashboard` always prints its full address with the token, reads it with sudo when the background service owns it, prints only the address with `--print-url`, and opens another machine's dashboard from the Mac with `--remote` (ssh tunnel) or `--remote --via-tailscale`.
- **dashboard split layout**: the dashboard shows Open PRs and Logs side by side with a divider you can drag (30% to 75%, double-click for 60%), remembers where you left it, and stacks the two on narrow screens.
- **overview merges cleanly**: two open PRs that both change the code and its overview text both merge, one after the other, with no new push: `kit overview confirm` writes a per-branch note and the Runner writes the area's `fingerprint:` line at merge.
