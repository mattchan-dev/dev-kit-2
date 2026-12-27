# Make the review guide path owner-only

status: done
done: 2026-12-27
added: 2026-12-19

Deferred from PR #63, To fix item 2cfe8943, for the Owner to decide. A PR that loosens the file named by `option review-guide` is reviewed under main's guide, but once it merges every later PR uses the loosened one. An owner-only row for that path (or the kit treating the named path as owner-only) would make guide edits need the Owner's yes. Not in the approved plan, so left out of #63.

Done: the Owner said yes on Dec 26. The Runner counts the file main names with `option review-guide` as owner-only, so a change to it shows in the sign-off box and never merges by itself.
