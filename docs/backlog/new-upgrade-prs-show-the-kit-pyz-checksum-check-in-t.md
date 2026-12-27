# Upgrade PRs show the kit.pyz checksum check in their evidence

status: open
added: 2026-12-26

A reviewer cannot check kit.lock's sha256 against the binary kit.pyz from the diff. Have kit upgrade put its checksum check and the new kit's version line in the PR's evidence. Raised on PR 71 (4850cc1a) and PR 78 (5dacb0f6).
