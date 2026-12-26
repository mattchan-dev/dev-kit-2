# The Feature proof mark says the "picked tests" row did not run on this commit. T

status: open
added: 2026-12-26

Reviewer note on PR #61 (reviewer claude, advice only, item fb6c88cc): The Feature proof mark says the "picked tests" row did not run on this commit. The reason given for that (the Runner reads feature rows from main's kit-settings) holds. Before merge, re-run `kit test-drive --feature "picked tests"` on the final head so the advisory evidence matches the merged commit.
