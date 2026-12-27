# sweep stops for a repo when a commit past the gate breaks kit-settings

status: open
added: 2026-12-17
kind: problem
guard: none yet

Before it runs, each repo's sweep reads kit-settings at main's tip (ws.settings_at(ws.tip())). A commit that reached main without the gate and breaks kit-settings makes that read fail, so the sweep stops for that repo and does not revert the commit. Read the settings from the newest commit the gate let through instead, or let the sweep revert even when the tip's settings do not parse.

The same fix covers two more reads of main's tip (tickets B-006 and B-007, merged into this one).

The sweep and the poll read the Owner and the other kit-settings from main's tip. A commit that reached main without the gate can name a new Owner, and the sweep then reports, rather than reverts, an owner-override commit that new Owner pushed. Runner hosts no longer follow such a pin (they take the Owner from the last followed commit), but the sweep and the poll should read settings from the newest commit the gate let through too.

auto_revert verifies pass certificates with ws.host_keys(tip). A commit that skips the gate and adds a host key at the tip, with a certificate it signed with that key, could make its own commit look certified to the sweep. Since #40 the hand-over walk takes keys from the followed commit; the sweep could use the same chain (keys from the commit before each one). Older than #40; raised in its review.
