# For every exempt PR, `with_review_request` calls `list_comments` on each poll an

status: open
added: 2026-12-26

Reviewer note on PR #75 (reviewer claude, advice only, item 957f9027): For every exempt PR, `with_review_request` calls `list_comments` on each poll and again in `merge`, separate from the comment fetch the To fix code already does. It is cheap, but passing in comments that were already fetched would avoid the second API call per poll.
