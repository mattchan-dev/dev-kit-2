"""Pass certificates: signed files under refs/kit/pass-certificates/<tree hash>, which only the Gatekeeper can push.

A certificate records the candidate tree, base commit, target branch, check depth, kit version and signing role.
`kit merge` and auto-revert accept a tree only when a certificate for exactly that tree verifies against the public
key in kit.lock on the target branch.
"""
import json
import time
from typing import Any, Dict, Optional, Tuple

from kit import gitutil, signer

REF_PREFIX = "refs/kit/pass-certificates/"
FIELDS = ("kind", "repo", "target", "base", "pr", "pr_head", "candidate_commit", "tree", "check", "kit_version",
          "kit_checksum", "signing_role", "host", "checks", "issued_at")


def payload(data: Dict[str, Any]) -> bytes:
    return (json.dumps({k: data.get(k) for k in FIELDS}, sort_keys=True, indent=1) + "\n").encode()


def new(repo: str, target: str, base: str, pr: int, pr_head: str, candidate_commit: str, tree: str, kit_version: str,
        kit_checksum: str, checks: list, check: str = "full-check", signing_role: str = "gatekeeper",
        host: str = "default") -> Dict[str, Any]:
    return {"kind": "kit-pass-certificate", "repo": repo, "target": target, "base": base, "pr": pr, "pr_head": pr_head,
            "candidate_commit": candidate_commit, "tree": tree, "check": check, "kit_version": kit_version,
            "kit_checksum": kit_checksum, "signing_role": signing_role, "host": host, "checks": checks,
            "issued_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def store(repo_dir: str, data: Dict[str, Any], signature: str) -> str:
    """Write the certificate as a commit under refs/kit/pass-certificates/<tree>; returns the ref."""
    blob_cert = gitutil.run(["hash-object", "-w", "--stdin"], cwd=repo_dir, input_text=payload(data).decode()).stdout.strip()
    blob_sig = gitutil.run(["hash-object", "-w", "--stdin"], cwd=repo_dir, input_text=signature).stdout.strip()
    tree = gitutil.run(["mktree"], cwd=repo_dir, input_text="100644 blob %s\tcertificate.json\n100644 blob %s\tcertificate.sig\n"
                       % (blob_cert, blob_sig)).stdout.strip()
    commit = gitutil.run(["commit-tree", tree, "-m", "pass certificate for tree %s (PR #%s)" % (data["tree"], data.get("pr"))],
                         cwd=repo_dir, env={"GIT_AUTHOR_NAME": "kit-gatekeeper", "GIT_AUTHOR_EMAIL": "kit-gatekeeper@localhost",
                                            "GIT_COMMITTER_NAME": "kit-gatekeeper", "GIT_COMMITTER_EMAIL": "kit-gatekeeper@localhost"}).stdout.strip()
    ref = REF_PREFIX + data["tree"]
    gitutil.run(["update-ref", ref, commit], cwd=repo_dir)
    return ref


def load(repo_dir: str, tree: str, ref_base: str = REF_PREFIX) -> Optional[Tuple[Dict[str, Any], bytes, str]]:
    ref = ref_base + tree
    raw = gitutil.show_bytes(ref, "certificate.json", cwd=repo_dir)
    sig = gitutil.show(ref, "certificate.sig", cwd=repo_dir)
    if raw is None or sig is None:
        return None
    try:
        data = json.loads(raw.decode())
    except ValueError:
        return None
    return data, raw, sig


def fetch(repo_dir: str, remote: str, env: Optional[Dict[str, str]] = None) -> None:
    gitutil.run(["fetch", "-q", "--no-tags", remote, "+%s*:%s*" % (REF_PREFIX, REF_PREFIX)], cwd=repo_dir, check=False, env=env)


def verify_tree(repo_dir: str, tree: str, host_keys: Dict[str, str], target: str, check: str = "full-check",
                signing_role: str = "gatekeeper") -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """(ok, reason, certificate) for a tree about to land on target."""
    found = load(repo_dir, tree)
    if found is None:
        return False, "no pass certificate for tree %s" % tree, None
    data, raw, sig = found
    if raw != payload(data):
        return False, "certificate for tree %s is not in canonical form" % tree, data
    key = host_keys.get(str(data.get("host") or "default"))
    if not key:
        return False, "certificate for tree %s names Runner host %r, which has no key in kit.lock" % (tree, data.get("host")), data
    if not signer.verify(key, raw, sig):
        return False, "certificate for tree %s is not signed by host %s's key in kit.lock" % (tree, data.get("host")), data
    if data.get("tree") != tree:
        return False, "certificate names tree %s, not %s" % (data.get("tree"), tree), data
    if data.get("target") != target:
        return False, "certificate is for target %s, not %s" % (data.get("target"), target), data
    if data.get("check") != check:
        return False, "certificate is for a %s, but %s needs a %s" % (data.get("check"), target, check), data
    if data.get("signing_role") != signing_role:
        return False, "certificate was signed by role %s, not %s" % (data.get("signing_role"), signing_role), data
    return True, "ok", data


def sign_and_store(repo_dir: str, key_path: str, data: Dict[str, Any]) -> str:
    return store(repo_dir, data, signer.sign(key_path, payload(data)))
