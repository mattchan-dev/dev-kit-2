# The review guide stays out of the scope only because of the static overlap check

status: open
added: 2026-12-26

Reviewer note on PR #72 (reviewer claude, advice only, item 2c5190b1): The review guide stays out of the scope only because of the static overlap check in `skip_scope_problem`. Scopes are glob patterns, so that pattern-against-pattern check is the weaker way to do it. `review_skip` could also refuse at run time when a changed file equals `guide_path(settings)`, the same way it refuses owner-only files through `owner_files_changed`.
