# Do not use up a wake when the agent session dies at once

status: open
added: 2026-12-18

PR #54 review note c8659a9e: sweep writes the started- marker as soon as start returns, so a session that dies right away (no claude on PATH, a bad token) uses up that set of open items for good; only kit watch status shows it.
