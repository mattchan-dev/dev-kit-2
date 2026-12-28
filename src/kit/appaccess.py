"""Evidence for GitHub App writers in the permission audit."""
from datetime import datetime
import hashlib
import json

from kit import errors


class NotFound(errors.KitError):
    pass


def observed_installations(gh, org):
    response = gh._call("GET", "/orgs/%s/installations?per_page=100" % org)
    rows = response["installations"]
    if not isinstance(rows, list):
        raise errors.KitError("invalid installations")
    yield from rows
    total = response.get("total_count")
    if type(total) is not int or len(rows) != total:
        raise errors.KitError("incomplete installations")


def bypass_mode(ruleset, app_id):
    actors = ruleset["bypass_actors"]
    if not isinstance(actors, list):
        raise errors.KitError("hidden bypass actors")
    modes = set()
    for actor in actors:
        kind = actor["actor_type"]
        if kind == "Integration":
            if type(actor["actor_id"]) is not int:
                raise errors.KitError("unknown integration")
            if actor["actor_id"] == app_id:
                modes.add(actor["bypass_mode"])
        elif kind not in ("OrganizationAdmin", "Team", "DeployKey"):
            raise errors.KitError("ambiguous bypass actor")
    if modes - {"always", "exempt", "pull_request"}:
        raise errors.KitError("unknown bypass mode")
    return next((mode for mode in ("exempt", "always", "pull_request") if mode in modes), "none")


CLASSIC = "branch only: classic main push restriction"
REVIEW = "branch only: main requires a PR with approval and no app bypass"
RESTRICTED = "branch only: main updates restricted"


HIDDEN = "unverified bypass list for ruleset "
DIRECT = "direct write: main unprotected"


def main_access(gh, repo, app):
    base = "/repos/" + repo
    if app["permissions"].get("administration") == "write":
        return "unverified: can change protection"
    if type(app["app_id"]) is not int or app["app_id"] <= 0:
        return "unverified: missing app ID"
    protected = gh._call("GET", base + "/branches/main")["protected"]
    if protected is False:
        return DIRECT
    if protected is not True:
        return "unverified: missing main protection"
    rules = gh._pages(base + "/rules/branches/main")
    try:
        classic = gh._call("GET", base + "/branches/main/protection")
    except NotFound:
        classic = {}
    restrictions = classic.get("restrictions")
    if restrictions and isinstance(restrictions["apps"], list):
        if all(type(row["id"]) is int and row["id"] > 0 and row["id"] != app["app_id"] for row in restrictions["apps"]):
            return CLASSIC
    hidden = set()
    blocked = set()
    bypass = set()
    checked = {}
    for rule in rules:
        kind = rule["type"]
        if kind not in ("update", "pull_request"):
            continue
        number = rule["ruleset_id"]
        if type(number) is not int or number <= 0:
            return "unverified: invalid ruleset"
        if number not in checked:
            checked[number] = gh._call("GET", base + "/rulesets/%d?includes_parents=true" % number)
        detail = checked[number]
        if (detail["id"] != number or detail["enforcement"] != "active" or detail["target"] != "branch"
                or detail["source_type"] not in ("Organization", "Repository")
                or detail["source_type"] != rule["ruleset_source_type"] or detail["source"] != rule["ruleset_source"]):
            return "unverified: inconsistent main rules"
        matches = [row for row in detail["rules"] if row["type"] == kind]
        if len(matches) != 1 or json.dumps(matches[0].get("parameters"), sort_keys=True) != json.dumps(rule.get("parameters"), sort_keys=True):
            return "unverified: contradictory main rules"
        if "bypass_actors" not in detail:
            hidden.add(kind)
            continue
        mode = bypass_mode(detail, app["app_id"])
        if mode != "none":
            bypass.add(mode)
        elif kind == "update":
            blocked.add(kind)
        else:
            params = rule.get("parameters", {})
            approvals = params.get("required_approving_review_count")
            fresh = params.get("dismiss_stale_reviews_on_push") is True or params.get("require_last_push_approval") is True
            if type(approvals) is int and approvals > 0 and fresh:
                blocked.add(kind)
    if checked:
        current = gh._pages(base + "/rules/branches/main")
        if json.dumps(current, sort_keys=True) != json.dumps(rules, sort_keys=True):
            return "unverified: effective main rules changed during audit"
    if hidden == {"pull_request", "update"} and len(checked) == 1:
        number, detail = next(iter(checked.items()))
        stamp = detail["updated_at"]
        if (detail["source_type"] == "Repository" and detail["source"] == repo and stamp.endswith("Z")
                and datetime.fromisoformat(stamp[:-1]).tzinfo is None and "T" in stamp):
            return HIDDEN + "%d at %s" % (number, stamp)
    if "pull_request" in blocked:
        return REVIEW
    if "update" in blocked:
        return RESTRICTED
    if hidden or classic:
        return "unverified: incomplete main protection evidence"
    if bypass:
        return "main bypass: " + ", ".join(sorted(bypass))
    return "unverified: no proven main review requirement"


UNAVAILABLE = (errors.KitError, ValueError, KeyError, TypeError, AttributeError)


def writers(gh, repo, suffix):
    org = repo.split("/")[0]
    for app in observed_installations(gh, org):
        name = "unknown installation"
        try:
            if isinstance(app["app_slug"], str) and app["app_slug"].strip():
                name = app["app_slug"] + suffix
            else:
                raise errors.KitError("missing installation name")
            permissions = app["permissions"]
            if not isinstance(permissions, dict) or not permissions:
                raise errors.KitError("incomplete installation permissions")
            if any(permissions.get(key, "none") not in ("none", "read", "write") for key in ("contents", "administration")):
                raise errors.KitError("unknown installation permissions")
            if permissions.get("contents", "none") in ("none", "read") and permissions.get("administration") != "write":
                continue
            scope = ""
            if permissions.get("contents") != "write":
                access = "unverified: administrative or unknown permissions"
            elif app["repository_selection"] == "all":
                if type(app["id"]) is not int or app["id"] <= 0:
                    raise errors.KitError("invalid installation ID")
                access = main_access(gh, repo, app)
                fields = [app["id"], app["app_id"], app["repository_selection"], permissions]
                if access == DIRECT or access.startswith(HIDDEN):
                    metadata = gh._call("GET", "/repos/" + repo)
                    if (metadata["private"] is not (access == DIRECT) or metadata["full_name"] != repo
                            or type(metadata["id"]) is not int or metadata["id"] <= 0 or metadata["default_branch"] != "main"):
                        raise errors.KitError("unexpected repository identity or visibility")
                    fields.append(metadata["id"])
                scope = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
            else:
                access = "unverified: Gatekeeper cannot confirm selected repository access"
        except UNAVAILABLE as exc:
            access = "unverified: " + (str(exc) if isinstance(exc, errors.KitError) else "incomplete GitHub data")
            yield {"kind": "audit", "name": name, "permission": access}
            continue
        yield {"kind": "app", "name": name, "permission": access, "scope": scope,
               "branch_only": "yes" if access in (CLASSIC, REVIEW, RESTRICTED) else "no"}
