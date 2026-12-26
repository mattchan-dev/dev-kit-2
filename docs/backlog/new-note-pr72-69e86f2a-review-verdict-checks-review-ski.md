# `review_verdict` checks `review_skipped` before `reviewer_rows`. A project with 

status: open
added: 2026-12-26

Reviewer note on PR #72 (reviewer claude, advice only, item 69e86f2a): `review_verdict` checks `review_skipped` before `reviewer_rows`. A project with a `skip-review` row but no reviewer rows therefore gets the mark "not used: under skip-review" instead of "skipped: no reviewer rows". No review comment is posted in that case either. This is harmless but slightly misleading.
