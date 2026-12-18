# sweep stops for a repo when a commit past the gate breaks kit-settings

status: open
added: 2026-12-17
kind: problem
guard: none yet

Before it runs, each repo's sweep reads kit-settings at main's tip (ws.settings_at(ws.tip())). A commit that reached main without the gate and breaks kit-settings makes that read fail, so the sweep stops for that repo and does not revert the commit. Read the settings from the newest commit the gate let through instead, or let the sweep revert even when the tip's settings do not parse.
