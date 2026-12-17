# scripts

covers: scripts/
fingerprint: scripts/=9822e56d0a0bcfcbef382b4e19058fcf7675c7cb

Build tooling.

- `build_pyz.py`: builds `kit.pyz` byte-for-byte reproducibly (fixed file order and times) and prints its sha256 checksum, the value `kit.lock` pins.

- `dedupe_kit_comments.py`: deletes the extra copies of a kit box (the sign-off box by default) on a PR and keeps the newest; it lists them unless given `--apply`, and needs a token that may delete the Gatekeeper's comments (the Owner's).
