# The isolation model has changed in kind. The old row blocked Bash, Edit and Writ

status: open
added: 2026-12-26

Reviewer note on PR #80 (reviewer claude, advice only, item 866a5b9b): The isolation model has changed in kind. The old row blocked Bash, Edit and Write outright. The new one lets Codex run shell commands and relies on a custom `kit-review` permissions profile. The live test (linked from the plan, not verifiable here) covered reading outside the packet and writing inside it. Nothing in the repo or the evidence shows that shell commands are cut off from the network; `
