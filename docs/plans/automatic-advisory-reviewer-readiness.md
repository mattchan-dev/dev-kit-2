# Automatic advisory reviewer readiness

Problem: releases currently require an administrator to run `kit peer-review --test codex` on the Mac. The host already polls as the Gatekeeper, which can start the isolated reviewer. All three Mac repositories currently share the same advisory reviewer command.

- The active Gatekeeper runs the existing connection/session/network probe for explicitly advisory, versioned reviewers from the certified target, even with no open PRs. No new sudo rule, credential, shell endpoint, or host job.
- The host caches one advisory attempt per reviewer configuration and observed executable version. Equivalent rows across repositories reuse it; a changed command or version needs a new probe. Failures are reported, not repeated every two minutes; the existing manual test remains the retry.
- Automatic readiness makes advisory reviews count as completed when their real review succeeds, never as trusted approvals. A trusted reviewer still requires the existing explicit test and Owner trust decision. Keep manual certificates independent.
- Publish the readiness result to the existing status/dashboard. No review text or session IDs in status.
- Verify through the fake-GitHub polling entry point with no PR, cache reuse, failed probe, version change, and a trusted row requiring its manual test. No real reviewer API or privileged command in tests.
