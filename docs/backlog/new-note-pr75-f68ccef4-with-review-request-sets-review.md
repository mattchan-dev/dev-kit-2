# `with_review_request` sets `review_requested=<scope>` on the returned record, bu

status: open
added: 2026-12-26

Reviewer note on PR #75 (reviewer claude, advice only, item f68ccef4): `with_review_request` sets `review_requested=<scope>` on the returned record, but nothing in the diff reads that key. Either use it (for example, to have the sign-off box say "review requested by the Owner") or drop it so it doesn't become dead data that later code copies.
