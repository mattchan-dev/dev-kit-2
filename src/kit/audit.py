"""`kit audit`: the permission audit. Lists every identity that can write to each repo and flags unexpected main writers and unknown access.

GitHub identities come from the GitHub interface (collaborators, teams, deploy keys, apps). Credentials on the Runner
host are found by looking for GitHub login files in the home folders of the kit's OS users: the runner and reviewer
users must hold none.
"""
import json
import os
import time
from typing import Dict, List

from kit import appaccess, errors, github, host as hostmod, osusers
from kit.settings import Settings

CREDENTIAL_FILES = [".git-credentials", ".config/gh/hosts.yml"]


def classify(identity: Dict[str, str], owner: str, app_login: str) -> str:
    if identity["kind"] == "user" and owner and identity["name"] == owner:
        return "Owner"
    if identity["kind"] == "app" and app_login and identity["name"] == app_login:
        return "Gatekeeper App"
    if identity["kind"] == "app" and identity.get("branch_only") == "yes":
        return "branch writer"
    return "unexpected"


def host_credentials(host: hostmod.Host) -> List[Dict[str, str]]:
    found = []
    for role in ("runner", "reviewer"):
        name = host.users().get(role)
        home = osusers.home(name)
        if home is None:
            continue
        for rel in CREDENTIAL_FILES:
            if home and os.path.exists(os.path.join(home, rel)):
                found.append({"kind": "host credential", "name": "%s user: ~/%s" % (role, rel), "permission": "maybe write"})
    return found


def run(repos: List[str], settings: Settings, host: hostmod.Host, gh: github.GitHub) -> Dict[str, object]:
    owner = settings.role_login("owner")
    app = settings.role_login("gatekeeper", "app")
    app_login = (app + github.APP_SUFFIX) if app and not app.endswith(github.APP_SUFFIX) else app
    report = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "repos": {}, "ok": True}
    extra = host_credentials(host)
    for repo in repos:
        rows = []
        try:
            identities = gh.write_identities(repo)
        except appaccess.UNAVAILABLE as exc:
            reason = str(exc) if isinstance(exc, errors.KitError) else "incomplete GitHub data"
            identities = [dict(kind="audit", name="GitHub", permission="unverified: " + reason)]
        for identity in identities:
            rows.append(dict(identity, role=classify(identity, owner, app_login)))
        for identity in extra:
            rows.append(dict(identity, role="unexpected"))
        report["repos"][repo] = rows
        if any(r["role"] == "unexpected" for r in rows):
            report["ok"] = False
    return report


def render(report: Dict[str, object]) -> str:
    lines = []
    for repo, rows in report["repos"].items():
        lines.append("%s:" % repo)
        for row in rows:
            mark = "ok  " if row["role"] != "unexpected" else "FLAG"
            lines.append("  %s %-15s %-14s %-24s %s" % (mark, row["role"], row["kind"], row["name"], row["permission"]))
        if not any(r["role"] == "Owner" for r in rows):
            lines.append("  note: the Owner has no write access listed here")
    lines.append("")
    lines.append("PASS: no unexpected main writers or unverified access" if report["ok"] else
                 "FAIL: resolve every FLAG before auto-merge can resume on this host")
    return "\n".join(lines)


def save(host: hostmod.Host, report: Dict[str, object]) -> str:
    folder = host.state_dir()
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "audit.json")
    with open(path, "w") as handle:
        json.dump(report, handle, indent=1, sort_keys=True)
    return path
