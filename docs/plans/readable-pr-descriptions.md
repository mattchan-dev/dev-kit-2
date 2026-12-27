# Explain PRs in plain language before release 13

A one-line changelog entry often leaves the reader guessing why a change matters. Start with what people will notice, then explain the problem, who it affects and any action they need to take. Keep implementation details separate and include them only when they help someone review the change.

Teach agents this order and give `kit pr` separate inputs for the explanation and optional technical details. Keep the short summary for the changelog and title. Preserve the explanation through later pushes and evidence updates. Keep older scripts working and give authors a reminder when they open a PR with just a summary. Give automated kit upgrades and scheduled checks useful descriptions too.

Verify the posted body and its updates on the fake GitHub. Check that the sign-off link stays first, the explanation precedes checks, technical details can be removed, and the session and preflight list still work. Exercise the same path in the existing PR evidence proof.

The testing section should point straight to the actual check results and proof. Link the author's published evidence and the Runner's current check and proof comments. Clearly label missing or stale evidence. Plain text is the default. Images are optional.
