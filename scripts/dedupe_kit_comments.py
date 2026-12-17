"""Delete the extra copies of a kit comment box (the sign-off box by default) that the Runner posted on a PR, keeping
the newest one. Lists what it would delete; deletes only with --apply.

Run it as someone who may delete the Gatekeeper's comments (the Owner, or the Gatekeeper App), with a token in GH_TOKEN:
    GH_TOKEN=$(gh auth token) python3 scripts/dedupe_kit_comments.py --repo org/name --pr 16 --pr 19 [--apply]
"""
import argparse
import json
import os
import sys
import urllib.request
from typing import Any, Dict, List

API = "https://api.github.com"


def same_login(first: str, second: str) -> bool:
    return first.lower().replace("[bot]", "") == second.lower().replace("[bot]", "")


def extra_copies(comments: List[Dict[str, Any]], marker: str, login: str) -> List[Dict[str, Any]]:
    """Every comment by login whose body starts with marker, except the newest (comments come oldest first)."""
    own = [c for c in comments if same_login(c["user"]["login"], login) and (c.get("body") or "").lstrip().startswith(marker)]
    return own[:-1]


def call(method: str, path: str, token: str) -> Any:
    request = urllib.request.Request(API + path, method=method, headers={
        "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(request, timeout=60) as response:
        raw = response.read()
    return json.loads(raw) if raw else None


def comments_of(repo: str, number: int, token: str) -> List[Dict[str, Any]]:
    found, page = [], 1
    while True:
        chunk = call("GET", "/repos/%s/issues/%d/comments?per_page=100&page=%d" % (repo, number, page), token)
        found += chunk
        if len(chunk) < 100:
            return found
        page += 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--pr", type=int, action="append", required=True, help="PR number (repeatable)")
    parser.add_argument("--marker", default="<!-- kit:sign-off -->", help="the box's first line")
    parser.add_argument("--login", default="kit-gatekeeper", help="who posted the box")
    parser.add_argument("--apply", action="store_true", help="delete them (default: only list them)")
    args = parser.parse_args()
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        print("set GH_TOKEN, for example GH_TOKEN=$(gh auth token)", file=sys.stderr)
        return 2
    for number in args.pr:
        extra = extra_copies(comments_of(args.repo, number, token), args.marker, args.login)
        print("PR #%d: %d extra %s comments by %s%s" % (number, len(extra), args.marker, args.login,
                                                        "; deleting" if args.apply and extra else ""))
        for comment in extra:
            if args.apply:
                call("DELETE", "/repos/%s/issues/comments/%d" % (args.repo, comment["id"]), token)
            else:
                print("  would delete %d (%s)" % (comment["id"], comment["created_at"]))
    if not args.apply:
        print("dry run: nothing deleted; add --apply to delete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
