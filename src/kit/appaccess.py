"""Evidence for GitHub App writers in the permission audit."""
from kit import errors


class NotFound(errors.KitError):
    pass


def complete_page(gh, path, key):
    response = gh._call("GET", path + "?per_page=100")
    rows = response[key]
    if not isinstance(rows, list) or len(rows) != response["total_count"]:
        raise errors.KitError("incomplete " + key)
    return rows


def covers(gh, app, repo):
    if app["repository_selection"] == "all":
        return True
    if app["repository_selection"] == "selected":
        path = "/user/installations/%d/repositories" % app["id"]
        return any(row["full_name"].lower() == repo.lower() for row in complete_page(gh, path, "repositories"))
    return False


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
REVIEW = "branch only: main requires a PR without app bypass"


def main_access(gh, repo, app):
    base = "/repos/" + repo
    if app["permissions"].get("administration") == "write":
        return "unverified: can change protection"
    if type(app["app_id"]) is not int or app["app_id"] <= 0:
        return "unverified: missing app ID"
    protected = gh._call("GET", base + "/branches/main")["protected"]
    if protected is False:
        return "direct write: main unprotected"
    if protected is not True:
        return "unverified: missing main protection"
    rules = gh._pages(base + "/rules/branches/main")
    try:
        classic = gh._call("GET", base + "/branches/main/protection")
    except NotFound:
        pass
    else:
        if not rules:
            restrictions = classic.get("restrictions")
            if restrictions and isinstance(restrictions["apps"], list):
                if all(type(row["id"]) is int and row["id"] > 0 and row["id"] != app["app_id"] for row in restrictions["apps"]):
                    return CLASSIC
            return "unverified: classic main protection"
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
                or detail["source_type"] != rule["ruleset_source_type"] or detail["source"] != rule["ruleset_source"]
                or kind not in {row["type"] for row in detail["rules"]}):
            return "unverified: inconsistent main rules"
        mode = bypass_mode(detail, app["app_id"])
        if mode == "none":
            blocked.add(kind)
        else:
            bypass.add(mode)
    if "pull_request" in blocked and "update" in blocked:
        return REVIEW
    if bypass:
        return "main bypass: " + ", ".join(sorted(bypass))
    return "unverified: no proven main review requirement"


UNAVAILABLE = (errors.KitError, ValueError, KeyError, TypeError, AttributeError)


def writers(gh, repo, suffix):
    org = repo.split("/")[0]
    for app in complete_page(gh, "/orgs/%s/installations" % org, "installations"):
        permissions = app["permissions"]
        if not isinstance(permissions, dict) or not permissions or not app["app_slug"]:
            raise errors.KitError("incomplete installation permissions")
        if permissions.get("contents", "none") in ("none", "read") and permissions.get("administration") != "write":
            continue
        try:
            if permissions.get("contents") != "write":
                access = "unverified: administrative or unknown permissions"
            elif covers(gh, app, repo):
                access = main_access(gh, repo, app)
            else:
                access = "unverified: repository selection"
        except UNAVAILABLE as exc:
            access = "unverified: " + (str(exc) if isinstance(exc, errors.KitError) else "incomplete GitHub data")
        yield {"kind": "app", "name": app["app_slug"] + suffix, "permission": access,
               "branch_only": "yes" if access in (CLASSIC, REVIEW) else "no"}
