# scripts

covers: scripts/
fingerprint: scripts/=b3d1267169e345e486b992d5ccde232b2661cac9
last-confirmed: no overview change (release_tag.py stops writing bytecode into the tree)

`build_pyz.py` builds `kit.pyz` byte-for-byte reproducibly (fixed file order and times) and prints its sha256 checksum, the value `kit.lock` pins.

`release_tag.py` is the release-tag door's locked command: it checks that HEAD is `main`'s tip and `release-N` is new, runs the tests on Python 3.9, builds kit.pyz twice and refuses if the builds differ, then posts a tag request that the Gatekeeper answers after the Owner's yes.
