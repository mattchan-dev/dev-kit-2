# Use one clock for override and quiet-period times

status: open
added: 2026-12-18

PR #54 review note 20ac81c6: owner_override and the answer quiet period compare GitHub created_at times with the Runner's time.time(), and head_seen falls back to 0 for heads checked before this release.
