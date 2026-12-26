# The checksum in `kit.lock` (`sha256:8088e65b…`) can't be checked against the new

status: open
added: 2026-12-26

Reviewer note on PR #71 (reviewer claude, advice only, item 4850cc1a): The checksum in `kit.lock` (`sha256:8088e65b…`) can't be checked against the new `kit.pyz` from this diff because the binary is opaque. The evidence shows no `kit upgrade` checksum check or `kit --version` output either. Trust in the binary depends entirely on that check, so a one-line log of it should be attached.
