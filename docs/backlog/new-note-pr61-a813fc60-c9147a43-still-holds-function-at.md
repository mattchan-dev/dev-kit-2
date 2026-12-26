# `c9147a43` still holds. `function_at` can match a `<module>` code object (`co_fi

status: open
added: 2026-12-26

Reviewer note on PR #61 (reviewer claude, advice only, item a813fc60): `c9147a43` still holds. `function_at` can match a `<module>` code object (`co_firstlineno == 1`) to a function that starts on line 1. This only causes extra picks, so it is harmless.
