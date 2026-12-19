# Add find_comment to the test fakes and drop the hasattr check

status: open
added: 2026-12-18

PR #54 review note 6d18adb2: watch.claimed_elsewhere checks hasattr(gh, find_comment) only to suit the test fakes.
