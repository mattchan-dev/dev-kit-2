# Preflight: good habits

Kit-managed and owner-only. Every plan and PR marks each habit **applied**, **skipped** with a reason, or **waived** (the Owner approves). `kit pr` writes the list; the preflight check fails if one is missing.

1. **Design first:** make the mistake impossible in code or structure first.
2. **Every correction becomes a check:** a fix that could recur gets a test, lint or rule.
3. **Feature proof with evidence:** "done" means shown working like a user would use it (screenshots, logs, video).
4. **Peer review (fresh session):** a session that did not write the change reviews it.
5. **Doors:** every item on the doors list needs the Owner's yes. Prefer archive to delete.
6. **No comments:** clear code; the lint message carries the "why".
7. **Clean up old patterns:** agents copy what they see; delete dead code.
8. **Property tests where useful:** generate inputs where examples miss cases.
9. **Formal model for hard state machines:** model-check what tests cannot cover.
10. **Reusable verify driver:** one script that drives the product like a user.
11. **Ban what is easy to misuse:** a lint with a clear message beats advice.
12. **Keep written rules thin:** if a rule can be a check, make it one.
13. **Plan first:** a new feature, data or API change, anything on the doors list, or anything the Owner asks to plan starts with a short plan in `docs/plans/<name>.md`; the PR links it. Smaller work may mark it skipped with a reason.
14. **Script the chore:** if a step is too tedious for a human to do by hand every time, it is too tedious for an agent too: make it a command, a generated file or a check.
