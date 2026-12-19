# Work out the To fix state once per poll

status: open
added: 2026-12-18

PR #54 review note c87b2e78: to_fix_state runs in peer_review and again in poll for every PR, doubling the comment and revision API calls; the two results can disagree within one poll.
