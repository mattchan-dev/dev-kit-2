# Catch related problems in one review

PR 90 went past the review limit as fresh sessions found one more variation of the same problem.
For release 13, help the reviewer and author cover related cases together.

- Ask for a full first pass. Group examples that share a cause and a fix, keeping independent fixes separate.
- Keep every round within the goal, regressions introduced here and applicable rules. Mention a serious
  unrelated risk to the Owner without making it a requested change or a reason to withhold approval.
- Give a returning reviewer both the full PR and the changes since the previous reviewed commit.
  Start with those changes, unresolved findings and the author's answers. Keep the full PR in scope for serious problems.
- Use Runner records for the same PR, ordered by time. If the target moved, the prior review failed,
  or the previous commit cannot be compared safely, use the full review. An answer alone has no code changes.
- In the To fix list, ask the author to check related cases and test the shared fix before pushing once.
- At the round limit, show the number of outstanding decisions separately from the zero tasks assigned
  to the agent. Explain that the Owner decides whether to continue and that another push restarts review.

Keep the checks, fresh sessions, verdicts, approval rules and round limit intact.
Verify in a sandbox that the second review can distinguish a new test from unchanged code, and still sees both.
Compare review rounds on later PRs before claiming a reduction.
