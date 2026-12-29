# Preflight: evidence and exceptions

Kit-managed and owner-only. On ordinary PRs, show what changed and the evidence. Kit reports what it can check, including **not used**. Mark exceptions **skipped** or **waived** with a reason. One-way requests still mark every habit.

1. **Plan and design first:** make the mistake impossible in code or structure; a new feature, data or API change, one-way door or anything the Owner asks to plan starts with a plan in `docs/plans/`.
2. **Every correction becomes a check:** a fix that could recur is covered by a test, lint or rule; a small change to an existing test counts the same as a new one.
3. **Feature proof with evidence:** "done" means shown working like a user would use it (screenshots, logs, video).
4. **Peer review (fresh session):** a session that did not write the change reviews it.
5. **One-way doors:** an irreversible decision needs the Owner's yes; prefer archive to delete.
6. **No comments:** clear code; the lint message carries the "why".
7. **Clean up old patterns:** agents copy what they see; delete dead code.
8. **Property tests where useful:** generate inputs where examples miss cases.
9. **Formal model for hard state machines:** model-check what tests cannot cover; propose one when a change adds a state machine with more than a few states.
10. **Reusable verify driver:** one script that drives the product like a user.
11. **Ban what is easy to misuse:** a lint with a clear message beats advice.
12. **Keep written rules thin:** if a rule can be a check, make it one.
13. **Script the chore:** if a step is too tedious for a human to do by hand every time, it is too tedious for an agent too: make it a command, a generated file or a check.
