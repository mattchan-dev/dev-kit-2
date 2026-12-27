# Review guide

Reviewers get this file once kit-settings names it with `option review-guide docs/REVIEW.md`.

Points that reviews of this project kept missing. Check the change against each one that applies.

1. **Proof on this commit.** A new or changed feature has evidence from this head. When the PR adds the feature row, only the author's test-drive exists: check that it is not marked stale. "No feature proofs ran" proves nothing when the change touches a feature.
2. **Tests that fail without the change.** A test that still passes with the change removed repeats the code back.
3. **Tests that don't depend on the machine.** No real OS users, home folders, root, shallow clones, Chrome or timing races. Use `harness.fake_os_users`, `trace_env.outer_env` and `trace_env.python_path`.
4. **Fakes that match the real thing.** Code tested only against the fake GitHub needs a check that the real call returns the same shape.
5. **Parallel work and clocks.** Processes that now run at once take the lock before writing shared state. Never compare clocks from different sources.
6. **Text read back from GitHub.** Quoting, a wrapped line or a blank line must not drop or forge a mark. Match the kit's own comments by author and marker.
7. **No silent fallbacks.** A fallback says so where the Owner will see it, and a status line reads differently for "nothing found" and "nothing checked".
8. **Docs that match the code.** kit-settings comments, docs/setup and the PR description agree with what the code does, and any state that can get stuck has a written way out.
9. **The pinned judge.** A settings change must not need a kit release that main does not pin yet.
10. **General kit code.** No hard-coded names of the kit's own functions in a tool meant for any project.
