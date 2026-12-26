# The diff only shows that `kit.pyz` is binary, so I could not check from these fi

status: open
added: 2026-12-26

Reviewer note on PR #78 (reviewer claude, advice only, item 5dacb0f6): The diff only shows that `kit.pyz` is binary, so I could not check from these files that its sha256 matches `5742eba1…c280` in `kit.lock`. The upgrade relies on the kit's checksum check and the Runner's full check to catch a mismatch. That check is also what the "Ban what is easy to misuse" skip relies on.
