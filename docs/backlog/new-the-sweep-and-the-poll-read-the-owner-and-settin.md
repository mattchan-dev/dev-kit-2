# the sweep and the poll read the Owner and settings from main's tip

status: open
added: 2026-12-17
kind: problem
guard: none yet

The sweep and the poll read the Owner and the other kit-settings from main's tip. A commit that reached main without the gate can name a new Owner, and the sweep then reports, rather than reverts, an owner-override commit that new Owner pushed. Runner hosts no longer follow such a pin (they take the Owner from the last followed commit), but the sweep and the poll should read settings from the newest commit the gate let through too.
