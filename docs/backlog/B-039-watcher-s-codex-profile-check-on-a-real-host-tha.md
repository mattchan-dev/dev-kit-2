# Watcher's Codex profile: check on a real host that Codex honours it

status: open
added: 2026-12-27

The tests for the watcher's Codex arguments (watch.codex_argv) repeat the argument builder, so they cannot catch a permissions profile that Codex reads differently. Run a real Codex session under that profile on a host and show that a write outside the worktree and a request to a host other than github.com both fail. kit peer-review --test now does this for a reviewer row's network access. Raised on PR 81 (543a62a4).
