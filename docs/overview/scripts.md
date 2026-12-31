# scripts

covers: scripts/
fingerprint: scripts/=623ebdf0d64e136fbe9e61bffc4d2fac1c22a5c4
last-confirmed: fix-verify-published-checksum

Build tooling.

- `build_pyz.py`: builds `kit.pyz` byte-for-byte reproducibly (fixed file order and times) and prints its sha256 checksum, the value `kit.lock` pins. It writes a temp file named for its own process, then renames it into place (or removes it when the build fails), so builds of one output at once never clash.

- `dedupe_kit_comments.py`: deletes the extra copies of a kit box (the sign-off box by default) on a PR and keeps the newest; it lists them unless given `--apply`, and needs a token that may delete the Gatekeeper's comments (the Owner's).

- `publish_release.py`: run by the kit release workflow's two jobs from the default branch on a checkout of a `release-N` tag: `build` runs the tag's tests on Python 3.9 and builds kit.pyz twice; `publish` runs no code from the tag, checks the build's sha256 against the tag request the Gatekeeper honoured (a tag with no door record only with `--manual`, from a run the Owner started), and attaches `kit.pyz`, `kit.pyz.sha256` and `install.sh` (made from the checked sha256) to the GitHub release through the gh CLI, never replacing a published kit.pyz. Before adding missing files on a retry, it checks any published checksum file against the downloaded archive. Publication retries use the registered projects at the time of the original request.

- `release_tag.py`: the release-tag door's locked command: it checks that HEAD is `main`'s tip and `release-N` is new, runs the tests in parallel on Python 3.9 in the heavy queue (the dashboard shows them as `release tests`), builds kit.pyz twice and refuses if the builds differ, then posts a tag request that the Gatekeeper answers after the Owner's yes. With `--prepare`, it also verifies the source certificate for a rollout.
