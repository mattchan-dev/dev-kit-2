# Retry a failed reviewer tool re-test

status: open
added: 2026-12-18

PR #54 review note e1e2fdd0: if retest_if_new_version fails once (for example out of quota) it saves a failing result and never tries again, so the trusted row stays advice until the Owner runs --test by hand.
