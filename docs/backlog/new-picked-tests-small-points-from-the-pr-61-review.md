# Picked tests: small points from the PR 61 review

status: open
added: 2026-12-26

Tie a non-Python script that a test runs to that test: the subprocess.Popen audit event gives the argv, so record any argv entry that is a repo file (12cb0bde). Use a plain if/else in the minimal runner in docs/setup/picked-tests.md (882f13b5). Merge the two repeated lines in the Limits of docs/plans/picked-tests.md (c46fcf0d). The forbid row misses the tuple form startswith(("KIT_", ...)); the row is in kit-settings, so it needs the Owner's yes (ad1a02bb).
