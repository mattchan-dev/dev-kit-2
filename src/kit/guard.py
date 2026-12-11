"""Agent worktrees only: tests, QA and uploads never run in the Owner's main clone of a project.

The main clone is a normal checkout with agent worktrees attached, or a path listed for this host (`main-clone path=`).
The runner's clean checkout and CI checkouts are allowed: the runner and gatekeeper OS users, the runner's own
environment (KIT_ROLE=runner or supervisor) and CI (CI=true) pass.
"""
import getpass
import os

from kit import errors, gitutil, host as hostmod


def refuse_in_main_clone(root: str, what: str = "kit check") -> None:
    if os.environ.get("CI", "").lower() == "true":
        return
    if os.environ.get("KIT_ROLE") in ("runner", "supervisor"):
        return
    host = hostmod.load()
    users = host.users()
    if getpass.getuser() in (users.get("runner"), users.get("gatekeeper")):
        return
    real = os.path.realpath(root)
    listed = real in host.main_clones()
    attached = not gitutil.is_linked_worktree(root) and gitutil.worktree_count(root) > 1
    if listed or attached:
        why = "it is listed as a main clone on this host" if listed else "it has agent worktrees attached"
        raise errors.KitError("%s refuses to run in the Owner's main clone (%s): %s. Work in an agent worktree "
                              "(`git worktree add ../my-task -b my-task`) and run it there." % (what, why, real))
