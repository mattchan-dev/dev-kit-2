"""The Runner host registry: which hosts exist and which one is active. Only the active host takes new jobs.

Stored in refs/kit/hosts in each repo (status.json-style JSON), written only by the Gatekeeper App with a
compare-and-swap push, so two hosts can never both believe they are active. Why a ref and not a kit-settings row:
switching hosts is an operational move that must happen in seconds (a host dies, the Owner leaves with the Mac), while
kit-settings changes need a PR and the Owner's yes. Trust is not in the registry: a certificate counts only if its
host's key is in kit.lock (owner-only), so a registry edit can move work between hosts but can never add a signer.

Switching: the old host is marked draining; it finishes the job in flight, takes no new one, then hands over by
writing the new host as active. `--force` hands over at once when the old host is gone.
"""
import json
import time
from typing import Any, Dict, Optional, Tuple

from kit import errors, gitutil

REF = "refs/kit/hosts"


def load(git_dir: str, env: Optional[Dict[str, str]] = None) -> Tuple[Dict[str, Any], Optional[str]]:
    """(registry, commit it was read from). Fetches the remote ref first."""
    fetched = gitutil.run(["fetch", "-q", "--no-tags", "origin", "+%s:%s" % (REF, REF)], cwd=git_dir, env=env, check=False)
    commit = gitutil.rev(REF, cwd=git_dir)
    if not commit:
        return {"active": None, "state": "none", "hosts": {}, "epoch": 0}, None
    if fetched.returncode:
        raise errors.KitError("cannot refresh the Runner host registry. Refusing to use a cached active host")
    data = json.loads(gitutil.show(REF, "hosts.json", cwd=git_dir) or "{}")
    data.setdefault("hosts", {})
    return data, commit


def save(git_dir: str, data: Dict[str, Any], expected: Optional[str], env: Optional[Dict[str, str]] = None) -> bool:
    """Compare-and-swap: write only if the remote ref is still `expected`. False when someone else wrote first."""
    data = dict(data, epoch=int(data.get("epoch", 0)) + 1, updated=time.time())
    blob = gitutil.run(["hash-object", "-w", "--stdin"], cwd=git_dir, input_text=json.dumps(data, indent=1, sort_keys=True)).stdout.strip()
    tree = gitutil.run(["mktree"], cwd=git_dir, input_text="100644 blob %s\thosts.json\n" % blob).stdout.strip()
    args = ["commit-tree", tree, "-m", "hosts: active=%s state=%s" % (data.get("active"), data.get("state"))]
    if expected:
        args += ["-p", expected]
    commit = gitutil.out(args, cwd=git_dir)
    lease = "--force-with-lease=%s:%s" % (REF, expected or "")
    proc = gitutil.run(["push", "-q", "--porcelain", lease, "origin", "%s:%s" % (commit, REF)], cwd=git_dir, env=env, check=False)
    if proc.returncode != 0:
        return False
    gitutil.run(["update-ref", REF, commit], cwd=git_dir)
    return True


def register(git_dir: str, name: str, os_name: str, env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Add this host. The first host to register becomes active; later ones start on standby."""
    for _ in range(5):
        data, commit = load(git_dir, env)
        if name in data["hosts"]:
            return data
        data["hosts"][name] = {"os": os_name, "added": time.time()}
        if not data.get("active"):
            data.update(active=name, state="active")
        if save(git_dir, data, commit, env):
            return data
    raise errors.KitError("could not register host %s: the registry kept changing" % name)


def may_take_jobs(data: Dict[str, Any], me: str) -> bool:
    return data.get("active") == me and data.get("state") == "active"


def request_switch(git_dir: str, to: str, force: bool = False, env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    for _ in range(5):
        data, commit = load(git_dir, env)
        if to not in data["hosts"]:
            raise errors.KitError("no host named %s; registered: %s" % (to, ", ".join(sorted(data["hosts"])) or "none"))
        if data.get("active") == to and data.get("state") == "active":
            return data
        if force or not data.get("active"):
            data.update(active=to, state="active", draining_to=None)
        else:
            data.update(state="draining", draining_to=to)
        if save(git_dir, data, commit, env):
            return data
    raise errors.KitError("could not switch: the registry kept changing")


def finish_drain(git_dir: str, me: str, env: Optional[Dict[str, str]] = None) -> bool:
    """Called by the draining host once it has nothing in flight: hand over to the new host."""
    data, commit = load(git_dir, env)
    if data.get("active") != me or data.get("state") != "draining" or not data.get("draining_to"):
        return False
    data.update(active=data["draining_to"], state="active", draining_to=None)
    return save(git_dir, data, commit, env)
