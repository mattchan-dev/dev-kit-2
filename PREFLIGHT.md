# Preflight: good habits

Kit-managed and owner-only. Every PR marks each habit. The kit sets every mark it can prove from evidence (`kit marks`); the agent writes only the judgment lines. A mark is **applied**, **not used** (a fact the kit states; it is not a skip), **skipped** with a reason, or **waived** (the Owner approves). Only skipped and waived marks go to the Owner's sign-off box. `kit pr` writes the list; the preflight check fails if one is missing.

1. **Plan and design first:** make the mistake impossible in code or structure first. A new feature, data or API change, a one-way door, or anything the Owner asks to plan starts with a short plan in `docs/plans/<name>.md`. The kit marks it applied when the PR adds a plan; otherwise write one line on the design and why no plan was needed.
2. **Every correction becomes a check:** a fix that could recur is covered by a test, lint or rule. A small change to an existing test counts the same as a new one. With a `fix-proof` row the Runner marks it applied when a changed test fails on main and passes on the PR.
3. **Feature proof with evidence:** "done" means shown working like a user would use it (screenshots, logs, video). The kit marks it applied when the proofs passed on this commit and the evidence is on the PR.
4. **Peer review (fresh session):** a session that did not write the change reviews it. The Runner marks it from the review that ran on this commit.
5. **One-way doors:** an irreversible decision (a one-way `door` row) needs the Owner's yes. The kit lists the yes ids, or says no one-way door was used. Prefer archive to delete.
6. **No comments:** clear code; the lint message carries the "why". With `option no-comments on` the kit's comment check sets the mark.
7. **Clean up old patterns:** agents copy what they see; delete dead code.
8. **Property tests where useful:** generate inputs where examples miss cases. The kit marks it applied when a `property` row ran on this commit. Add one when a change adds a parser, serializer or encoder.
9. **Formal model for hard state machines:** model-check what tests cannot cover. Propose one when a change adds a state machine with more than a few states.
10. **Reusable verify driver:** one script that drives the product like a user. The kit marks it applied when the `feature` rows ran on this commit. Add a `verify` row when the project reaches its third feature proof.
11. **Ban what is easy to misuse:** a lint with a clear message beats advice.
12. **Keep written rules thin:** if a rule can be a check, make it one. The kit marks it applied when the PR adds no prose rules to AGENTS.md, CLAUDE.md or PREFLIGHT.md; otherwise say why each one cannot be a check.
13. **Script the chore:** if a step is too tedious for a human to do by hand every time, it is too tedious for an agent too: make it a command, a generated file or a check.
