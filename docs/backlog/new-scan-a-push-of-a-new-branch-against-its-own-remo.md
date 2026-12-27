# Scan a push of a new branch against its own remote, not every remote. It worked

status: open
added: 2026-12-27

Deferred from PR #90, To fix item b8e7c3ac: Scan a push of a new branch against its own remote, not every remote. It worked this way before PR 90. The scan does not know the destination: the pre-push hook would have to pass the remote's name, which changes the hook in every installed project. Scanning all history for every new branch instead would block each one on an old secret that is already public.
