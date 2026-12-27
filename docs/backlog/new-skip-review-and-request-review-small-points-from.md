# Skip review and request review: small points from the PR 72 and 75 reviews

status: open
added: 2026-12-26

review_skip refuses at run time when a changed file is the review guide, as it does for owner-only files, instead of relying on the pattern check in skip_scope_problem (2c5190b1). With a skip-review row and no reviewer rows the mark reads 'not used: under skip-review'; it should read 'skipped: no reviewer rows' (69e86f2a). Assert that the changed lists in supervise and marks.from_git come from changed_paths (f0e92112). with_review_request fetches comments again on each poll and in merge; pass in the ones already fetched (957f9027). Say where request-review is introduced that a request cannot be taken back (a77a1433). Use the review_requested key on the record or drop it (f68ccef4).
