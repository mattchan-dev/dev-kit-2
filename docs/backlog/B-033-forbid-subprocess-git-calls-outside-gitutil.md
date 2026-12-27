# Forbid subprocess git calls outside gitutil

status: done
done: 2026-12-27
added: 2026-12-20

gitutil.as_user covers only git calls made through gitutil; a forbid row for subprocess.run(["git" outside src/kit/gitutil.py would make the read-as-gatekeeper guarantee structural. kit-settings is Owner-only, so the row needs the Owner's yes. Raised in PR #67's review.

The Owner said yes on Dec 26. The forbid row is in kit-settings for src/, with the seven files that call git directly today as exceptions (checks, dashboard, github, overview, runas, secretguard, and gitutil itself). The PR after that one moved those calls into gitutil and dropped the six exceptions (plan docs/plans/git-through-gitutil.md).
