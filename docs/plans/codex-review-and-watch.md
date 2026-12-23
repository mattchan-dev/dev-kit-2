# Codex for peer review and PR follow-up

New Kit setups should work with a Codex login for each OS role. The reviewer stays read-only and advisory. The PR follow-up agent runs separately as the Agent and works in a linked worktree.

- Make Codex the optional peer reviewer offered by the setup tour. Use the Runner's existing JSON verdict and session parsing.
- Add `kit watch --agent codex` and use it for new watcher installs in the setup wizard. Existing Claude and custom-agent timers continue using their configured commands.
- Let Codex edit the linked worktree and its Git metadata. Keep Git configuration and hooks read-only. Limit shell network access to GitHub. Keep unrelated files and services outside the writable scope.
- Test the reviewer row, both watcher choices, the generated timer and the Codex invocation. Verify staging, committing and a GitHub request in a sandbox on the ThinkPad before switching its timer.
