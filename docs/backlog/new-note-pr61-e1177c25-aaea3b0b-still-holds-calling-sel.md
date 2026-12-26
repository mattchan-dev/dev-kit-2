# `aaea3b0b` still holds. Calling `self.setUp()` again inside `EditsTest` loops wo

status: open
added: 2026-12-26

Reviewer note on PR #61 (reviewer claude, advice only, item e1177c25): `aaea3b0b` still holds. Calling `self.setUp()` again inside `EditsTest` loops would read better as `subTest` plus a helper.
