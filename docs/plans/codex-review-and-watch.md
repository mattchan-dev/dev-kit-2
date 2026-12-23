# Codex for peer review and PR follow-up

New Kit setups should work with a Codex login for each OS role. The reviewer stays read-only and advisory. The PR follow-up agent runs separately as the Agent and works in a linked worktree.

- Make Codex the optional peer reviewer offered by the setup tour. Use the Runner's existing JSON verdict and session parsing.
- Add `kit watch --agent codex` and use it for new watcher installs in the setup wizard. Existing Claude and custom-agent timers continue using their configured commands.
- Let Codex edit the linked worktree and its Git metadata. Keep other worktrees, Git configuration and hooks read-only. Limit shell network access to GitHub. Keep unrelated files and services outside the writable scope.
- Test the reviewer row, both watcher choices, the generated timer and the Codex invocation. Verify staging, committing and a GitHub request in a sandbox on the ThinkPad before switching its timer.

## Live ThinkPad verification

The real ChatGPT-authenticated Codex CLI (0.180.0) read the PR context on stdin and wrote, staged and committed a change in a disposable linked worktree. The watcher sandbox reached the GitHub API and denied access to an unrelated host. A second sandbox check fetched and pushed with Git on its own tracked fixture branch and denied writes to another worktree. [Live watcher output](https://github.com/mattchan-dev/dev-kit-2/pull/81#issuecomment-8005351987)

Kit loaded the exact proposed reviewer row and ran the real CLI under the separate reviewer user. It found a fresh session ID and parsed a verdict after Codex read the packet. The sandbox blocked writes and reads outside the packet. [Live reviewer output](https://github.com/mattchan-dev/dev-kit-2/pull/81#issuecomment-8005417963)
