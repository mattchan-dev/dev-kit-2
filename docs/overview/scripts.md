# scripts

covers: scripts/
fingerprint: scripts/=9822e56d0a0bcfcbef382b4e19058fcf7675c7cb

`build_pyz.py` builds `kit.pyz` byte-for-byte reproducibly (fixed file order and times) and prints its sha256 checksum, the value `kit.lock` pins.

`release_tag.py` is the release-tag door's locked command: it checks that HEAD is `main`'s tip and `release-N` is new, runs the tests on Python 3.9, builds kit.pyz twice and refuses if the builds differ, then posts a tag request that the Gatekeeper answers after the Owner's yes.
