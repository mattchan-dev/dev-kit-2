# A shell or other non-Python script that a test runs (`sh tests/verify.sh …`) is 

status: open
added: 2026-12-26

Reviewer note on PR #61 (reviewer claude, advice only, item 12cb0bde): A shell or other non-Python script that a test runs (`sh tests/verify.sh …`) is never tied to that test, because only Python is traced. The `subprocess.Popen` audit event already gives the argv. Recording any argv entry that resolves to a repo file as an opened file would tie such scripts at almost no cost. This is optional; the limit is already documented.
