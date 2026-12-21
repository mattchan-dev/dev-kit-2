# Model the skip-review merge path in the runner pr lifecycle model

status: open
added: 2026-12-21

PR 72 adds a merge with no peer review (skip-review rows, Owner's approval only). The runner pr lifecycle model does not know it; add a skip flag so its approval invariant also covers this path. From reviewer note c12459b9 on PR 72.
