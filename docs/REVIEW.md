# Review guide

The project's checklist for peer reviewers. Each point comes from a finding that came up in more than one review. Check the change against every point that applies, and name the point in any finding it leads to.

## Proof on this exact commit

1. A new or changed feature needs evidence from this commit. The Runner runs only feature rows that are already on main, so a PR that adds a row has only the author's test-drive. Check that the author evidence is for this head and not marked stale. (PRs 43, 52, 55, 59)
2. "No feature proofs ran" is not evidence that something works. If the PR says it works, or a merge depends on a step (such as `kit peer-review --test`), look for proof of that step. (PRs 42, 50, 55)
3. A full check that failed on an earlier head needs a fix, or a reason it was unrelated, before you approve the next head. (PRs 42, 50)
4. The branch must merge cleanly into main. A review of a head that does not merge checks nothing the Runner can certify. (PRs 51, 52, 56)

## Tests that prove something

5. A new test must fail without the change. A test that still passes when the flag is ignored or the branch removed repeats the code back. (PR 9, PR 46)
6. Tests must not depend on the machine: real OS users, home folders, `pwd`, root, a shallow clone, Chrome, or wall-clock timing. Use `harness.fake_os_users`, `harness.outer_env` and `harness.python_path`. (PRs 11, 38, 51, 59)
7. Tests must not count on two timed runs overlapping, or on one process finishing first. (PR 51)
8. Code tested only against the fake GitHub needs a check that the real `github.py` call returns the same shape (int, dict or None). (PR 62)

## State, processes and clocks

9. Anything that now runs in parallel (`runner poll --pr N` children, queue slots) must not write the same state file without the lock, or read it while another process writes. (PR 51)
10. Do not compare clocks from different sources (wall clock with `ps` etime, or two different "now"s). A host that sleeps, such as WSL2, drifts them apart. (PR 56, B-028)
11. A fallback that quietly changes behaviour (cores instead of the host's `slots=`, a missing guide, an unreadable config) must say so where the Owner will see it. (PRs 51, 63)

## Text from GitHub and from users

12. Text the kit reads back from GitHub (PR bodies, comments, marks) must be parsed so that quoting, a wrapped line or a blank line cannot drop or forge a mark. Match the kit's own comments by author and marker, never by marker alone. (PR 52; find_comment bug, PR 33)
13. A search by branch must use `owner:branch`, or GitHub ignores the filter. (find_pr bug)
14. Shell command lines must be judged as the shell runs them (`sh -c 'cd x && python3 ...'`), not word by word. (PR 59)

## Owner-facing text says what is true

15. A status line must read differently when nothing was found and when nothing was checked (say which run it covers). (PR 42)
16. Comments in kit-settings, docs/setup and the PR description must agree with what the code does; when two places disagree, find out which is true and fix the other. (PR 50)
17. The README diagram and docs/HOW_IT_WORKS.md must still describe the flow after the change, including any new actor (a scheduled agent, a new host role). (PRs 47, 54)
18. Write down the recovery step for any state that can get stuck (a stale reviewer test, a pinned judge that cannot merge its own upgrade). (PR 50; trusted-reviewer order)
19. The PR's title and first line state its purpose, not its last commit's message. (PRs 31, 55)

## Design

20. Kit code stays general: no hard-coded names of the kit's own functions in a tool meant for any project. (PR 52)
21. Changes to the Runner's judge reach hosts only after a release is pinned. Check that a settings change does not need a kit that is not pinned yet (trusted=yes before the trust option was released would have frozen merges). (PRs 29, 50)
22. Keep a PR to one user-visible change where you can; a release PR that bundles many features makes every review round expensive. Say so as a NOTE, not a blocker. (B-021, B-022, B-027)
