# Release door: the Gatekeeper tags main after the Owner's yes

Asked by the Owner on Dec 17, 2026; the Owner chose option A (the Gatekeeper pushes the tag; the Agent stays read-only). Goes with docs/plans/two-way-doors.md, which renames the ask-first kind to two-way in the same PR.

## Goal

A kit release is the tag `release-N` on `main`, and kit.pyz is published from it. Tagging cannot be undone in practice (people download the release), so it is a one-way door: the Owner says yes to each release, and the Agent, which has no write access, never pushes the tag itself.

## Change

1. `scripts/release_tag.py` (no arguments): refuses unless HEAD is the upstream target's tip and the tree is clean; N is the highest `release-N` tag + 1 and it refuses if that tag exists; runs the tests on Python 3.9; builds kit.pyz twice with `scripts/build_pyz.py` and refuses if the two differ; posts a tag request (a marker comment naming `release-N` and the commit) in the "kit: door requests" issue; prints the tag, the commit and kit.pyz's sha256.
2. The Runner's poll answers each tag request in that issue. It creates `release-N` at the commit through the GitHub API, and comments the result, only when: an Owner `kit door yes <id>` for the release door's request on that commit came after the id's previous `kit door used <id>`, a `used` marker from the Agent or the Owner follows it (the door ran), no earlier request already spent that run, the commit is on `main`, and the tag is the next number. Anything else is answered with the reason and reported in the poll summary. Only the Gatekeeper's own result comments mark a request answered, so a request is answered once.
3. `kit-settings` (owner-only; approved in this plan): `door release-tag one-way run="python3 scripts/release_tag.py" msg="..."` and `feature release-door proof="python3 tests/proofs/release_door.py"`. `release-door` goes in docs/GLOSSARY.md.
4. Docs: release steps in docs/setup/doors-and-review.md and docs/STATUS.md, and the Owner's one-time GitHub tag ruleset that blocks deleting or moving `release-*` tags.

## Out of scope

Tagging anything now, merging, the kit-release workflow that publishes kit.pyz from a tag (a separate PR; it should drop `--clobber`), other projects.

## Done when

`tests/test_release_door.py`: no yes, no tag; a reused yes makes no second tag; a commit not on main is refused; the happy path creates exactly one tag; plus the two-way rename cases. The feature proof `release-door` (scratch repo and fake GitHub) shows the door asking first, `release-1` created only after the yes, and a second run on the same yes refused.
