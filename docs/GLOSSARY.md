# Glossary

The users' own words for features, alphabetical. Feature proofs are named with these words.

- **check cache**: `kit check` on an agent's machine skips a project check (like the test suite) that already passed on exactly the same code, so a re-run takes about a second instead of minutes; any edit to the tracked or untracked files runs it again (git-ignored files such as a virtualenv, and packages installed outside the repo such as `pip install --user`, are not watched, so a check that depends on them sets `cache=no`), and the Runner, CI and failures never use the cache.
- **dashboard open anywhere**: `kit dashboard` always prints its full address with the token, reads it with sudo when the background service owns it, prints only the address with `--print-url`, and opens another machine's dashboard from the Mac with `--remote` (ssh tunnel) or `--remote --via-tailscale`.
- **dashboard split layout**: the dashboard shows Open PRs and Logs side by side with a divider you can drag (30% to 75%, double-click for 60%), remembers where you left it, and stacks the two on narrow screens.
- **fix proof**: a test the PR changed fails on main and passes on the PR, which shows the correction is caught by a check.
- **hotspots report**: `kit report hotspots` lists, over all of the code, the parsers and text round trips where a property test pays off and the status strings a value moves between where a model would, and says which ones a `property` row already covers; the nightly run prints it.
- **kit pr posts evidence**: after the Agent's `kit test-drive`, `kit pr` puts that proof on the PR: the files on an evidence ref in the Agent's fork, and one comment showing each proof's result, pictures and the last lines of its logs and output.
- **merge gate**: the Runner holds the merge while the Owner's To fix items or a trusted reviewer's blocker are not ticked.
- **overview merges cleanly**: two open PRs that both change the code and its overview text both merge, one after the other, with no new push: `kit overview confirm` writes a per-branch note and the Runner writes the area's `fingerprint:` line at merge.
- **parallel full checks**: a Runner host checks as many PRs at once as it has heavy slots (one per 6 cores, 1 to 3; `queue heavy slots=N` in the host config overrides it), each in its own process with its share of the cores (`KIT_CPUS`); a 1-slot host checks them one after another.
- **publish on tag**: when a `release-N` tag appears, the kit release workflow builds kit.pyz and publishes it with its sha256 file as that tag's GitHub release, only if it is the kit.pyz the Owner said yes to at the release door; a tag made outside the door is published only when the Owner starts the workflow by hand, and a published kit.pyz is never replaced.
- **release-door**: the Agent asks for the next release with `kit door release-tag`; after the Owner's yes, the Gatekeeper tags `main` as `release-N` (once per yes), and kit.pyz is published from that tag.
- **review loop**: every problem on a PR goes back to the agent through one To fix list until it is fixed, answered or ticked by the Owner.
- **review items survive a failed check**: when the Runner's full check fails on a new push (a merge conflict, say), no review runs on it, and the To fix list keeps the reviewer items still open from the earlier head instead of dropping them.
- **scripted marks**: the kit sets the preflight marks it can prove and writes them in the PR body; the agent marks only judgment habits.
- **two-way door**: a door whose action can be undone; the Owner may say yes to all of them for a while (`kit door yes two-way`). Its old name was ask-first. A one-way door cannot be undone and needs a yes for every run.
