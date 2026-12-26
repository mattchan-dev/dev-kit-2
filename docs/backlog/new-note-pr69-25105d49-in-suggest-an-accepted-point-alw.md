# In `suggest`, an "accepted" point always becomes "in-pr" in the same pass, so a 

status: open
added: 2026-12-26

Reviewer note on PR #69 (reviewer claude, advice only, item 25105d49): In `suggest`, an "accepted" point always becomes "in-pr" in the same pass, so a `reject:` on an accepted point can never take effect. Only open points can really be rejected. This is harmless and is covered by the deferred 921d890c.
