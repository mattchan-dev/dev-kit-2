# seed a new Runner host's certified-pin cache from the active host

status: open
added: 2026-12-17

A first walk of the certified-pin chain (a new or standby host, or a deleted pin.json) checks every commit since kit.lock landed. GitHub keeps push records for a limited time, so an old Owner-override pin change may no longer be verified, and a certificate stored per tree can be replaced by a later certified revert to the same tree. The host then follows an older pin until the next certified pin change. Seeding the cache from the active host (or from a signed record of each followed commit) would avoid that.
