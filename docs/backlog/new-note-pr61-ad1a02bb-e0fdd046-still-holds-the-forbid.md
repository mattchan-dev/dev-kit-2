# `e0fdd046` still holds. The forbid row does not catch the tuple form `startswith

status: open
added: 2026-12-26

Reviewer note on PR #61 (reviewer claude, advice only, item ad1a02bb): `e0fdd046` still holds. The forbid row does not catch the tuple form `startswith(("KIT_", ...))`. A pattern like `startswith(("KIT_"` would close the gap cheaply.
