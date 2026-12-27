# Publish on tag: prove the CI build matches the door's host build

status: done
done: 2026-12-26
added: 2026-12-18

The door builds kit.pyz on the Agent's host; the kit release workflow rebuilds it on GitHub's runner with uv's Python 3.9, a fresh checkout, other mtimes and umask. The proof and tests build both on one host, so byte-for-byte equality across hosts is unproven; if it differs, every door publish is refused. Watch the first live run, or have the proof build in two different temp checkouts with different umask. From PR 53 review note 93ee00c2.
