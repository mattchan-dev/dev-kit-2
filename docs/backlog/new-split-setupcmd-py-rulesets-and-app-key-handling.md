# Split setupcmd.py: rulesets and App key handling in their own modules

status: open
added: 2026-12-20

setupcmd.py covers status, the guided flow, agent setup, rulesets, App key handling and host join (~900 lines). Move kit github protect (rulesets) and kit app add-key into their own modules. Raised in PR #67's review.
