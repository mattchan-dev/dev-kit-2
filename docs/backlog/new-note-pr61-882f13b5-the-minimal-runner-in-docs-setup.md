# The minimal runner in `docs/setup/picked-tests.md` uses `walk(item) if … else te

status: open
added: 2026-12-26

Reviewer note on PR #61 (reviewer claude, advice only, item 882f13b5): The minimal runner in `docs/setup/picked-tests.md` uses `walk(item) if … else tests.append(item)` as a statement. A plain `if`/`else` would be clearer, since this is code people will copy.
