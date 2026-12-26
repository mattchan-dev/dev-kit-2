# The answer to `399df1df` says "fixed in 7929495: changed_paths lists both names 

status: open
added: 2026-12-26

Reviewer note on PR #72 (reviewer claude, advice only, item f0e92112): The answer to `399df1df` says "fixed in 7929495: changed_paths lists both names of a rename", but the diff does not touch `src/kit/gitutil.py`. So `changed_paths` must already have worked that way on main. The new test pins that, which is good. Nothing in the diff shows that the `changed` lists in `supervise` and `marks.from_git` come from `changed_paths`; a one-line assertion or a short comment i
