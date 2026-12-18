# scripts

covers: scripts/
fingerprint: scripts/=9b5924547c1e2e9fa9c26d902554481cd0b20f5d
last-confirmed: combine-dashboard-followups

Build tooling.

- `build_pyz.py`: builds `kit.pyz` byte-for-byte reproducibly (fixed file order and times) and prints its sha256 checksum, the value `kit.lock` pins.

- `dedupe_kit_comments.py`: deletes the extra copies of a kit box (the sign-off box by default) on a PR and keeps the newest; it lists them unless given `--apply`, and needs a token that may delete the Gatekeeper's comments (the Owner's).

- `release_tag.py`: the release-tag door's locked command: it checks that HEAD is `main`'s tip and `release-N` is new, runs the tests on Python 3.9, builds kit.pyz twice and refuses if the builds differ, then posts a tag request that the Gatekeeper answers after the Owner's yes.
