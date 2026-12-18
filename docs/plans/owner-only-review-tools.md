# How many trusted reviewer tools owner-only changes need

Asked by the Owner on Dec 17, 2026: the Claude reviewer should count, and owner-only changes should need one trusted tool, not two.

## Change

- `option owner-only-review-tools N` in kit-settings: how many different trusted tools must approve a PR that changes owner-only files. Default 1; a project that wants a second model sets 2. A value that is not a whole number of 1 or more fails the settings check, and the merge rule refuses owner-only changes until it is fixed.
- Docs: docs/setup/doors-and-review.md and the commented line in the kit-settings template.

## Order (why `trusted=yes` is not in this PR)

The Runner judges with the kit that `kit.lock` pins (release-4), which still asks for two different tools on every owner-only change once any row is trusted. Setting `trusted=yes` on the claude row before a kit with this change is pinned would block every owner-only PR, including the `kit.lock` upgrade itself. So: release a kit with this change, pin it in `kit.lock`, then a one-line kit-settings PR sets `trusted=yes` on the claude row. A review counts only after `kit peer-review --test claude` passes on the Runner host.

## Done when

tests/test_review_hardening.py: one tool is enough by default, 2 needs two different tools (one tool twice counts once), bad values fail the settings check and block owner-only merges. tests/test_doors_review.py: an owner-only PR merges with one trusted tool by default, and with `owner-only-review-tools 2` it waits for the second tool.
