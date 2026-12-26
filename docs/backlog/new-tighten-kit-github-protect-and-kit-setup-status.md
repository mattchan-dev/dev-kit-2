# Tighten kit github protect and kit setup status

status: open
added: 2026-12-26

Five open points from PR #86's last review, all in src/kit/setupcmd.py and docs/setup/start-here.md. (1) 568ee3b5: when the bypass list of protect-main cannot be read, kit github protect goes on as if nobody else were on it; tell a missing ruleset from an unreadable one, stop on the second, and test it with --apply. (2) 1de34b85: protect-main targets the default branch while settings and status read main; target refs/heads/main and check that an existing ruleset covers it. (3) d5c22bfe: kit setup status accepts any GitHub App on the bypass list; check the Gatekeeper's App id, or say unknown. (4) b7f0de8c: empty or damaged base64 text of kit-settings counts as real settings; refuse it, with tests for both. (5) 9ba9ccdb: the setup guide promises that only the App and admins can update main; make that true with points 1 and 2, or say less.
