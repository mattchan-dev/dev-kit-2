# The sweep checks certificates with the tip's host keys

status: open
added: 2026-12-18
kind: problem
guard: none yet

auto_revert verifies pass certificates with ws.host_keys(tip). A commit that skips the gate and adds a host key at the tip, with a certificate it signed with that key, could make its own commit look certified to the sweep. Since #40 the hand-over walk takes keys from the followed commit; the sweep could use the same chain (keys from the commit before each one). Older than #40; raised in its review.
