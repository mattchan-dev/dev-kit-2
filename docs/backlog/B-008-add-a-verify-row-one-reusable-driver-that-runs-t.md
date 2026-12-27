# Add a verify row: one reusable driver that runs the kit like a user

status: done
done: 2026-12-26
added: 2026-12-18

kit-settings has 11 feature rows and no verify row, so the Reusable verify driver habit is skipped on every PR with the kit's hint as its only reason. Add a verify row (one script driving the kit end to end in a sandbox) so the habit can be applied. Raised in PR 53 review (ca49cbee); a project-wide gap, not specific to publish on tag.
