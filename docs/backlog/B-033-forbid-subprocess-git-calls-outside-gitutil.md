# Forbid subprocess git calls outside gitutil

status: open
added: 2026-12-20

gitutil.as_user covers only git calls made through gitutil; a forbid row for subprocess.run(["git" outside src/kit/gitutil.py would make the read-as-gatekeeper guarantee structural. kit-settings is Owner-only, so the row needs the Owner's yes. Raised in PR #67's review.

The Owner said yes on Dec 26. The forbid row is in kit-settings for src/, with the seven files that call git directly today as exceptions (checks, dashboard, github, overview, runas, secretguard, and gitutil itself). Left to do, in the PR after this one: move those calls into gitutil and drop the six exceptions.
