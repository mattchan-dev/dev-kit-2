"""Everything the kit asks of GitHub, behind one small interface.

`FakeGitHub` keeps its state in a JSON file (KIT_GITHUB_FAKE) and uses local bare repos as the remotes, so the whole
gate can be tested on one machine. `RealGitHub` talks to the REST and GraphQL APIs with the standard library:
as the Gatekeeper App (a 1-hour installation token minted from the App's private key) or as the agent (`gh auth token`).
"""
import base64
import calendar
import contextlib
import fcntl
import http.client
import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Iterator, List, Optional

from kit import appaccess, errors, gitutil

APP_SUFFIX = "[bot]"


class ForkUnavailable(errors.KitError):
    """GitHub cannot show the private fork itself, not just its evidence ref."""


class GitHub:
    """The interface. PR dicts: number, title, body, author, head_sha, head_ref, base, labels, created_at, url."""

    login = ""

    def list_open_prs(self, repo: str) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def get_pr(self, repo: str, number: int) -> Dict[str, Any]:
        raise NotImplementedError

    def closed_branch(self, repo: str, branch: str) -> bool:
        raise NotImplementedError

    def find_pr(self, repo: str, head_ref: str) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def create_pr(self, repo: str, head: str, base: str, title: str, body: str) -> int:
        raise NotImplementedError

    def update_pr(self, repo: str, number: int, title: Optional[str] = None, body: Optional[str] = None) -> None:
        raise NotImplementedError

    def reviews(self, repo: str, number: int) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def upsert_comment(self, repo: str, number: int, marker: str, body: str) -> int:
        """Edit this login's own box (the newest comment of ours that starts with marker), or post one."""
        existing = self.find_comment(repo, number, marker, self.login)
        if not existing:
            return self.add_comment(repo, number, body)
        if existing["body"] != body:
            self.edit_own_comment(repo, existing["id"], body)
        return existing["id"]

    def edit_own_comment(self, repo: str, comment_id: int, body: str) -> None:
        raise NotImplementedError

    def find_comment(self, repo: str, number: int, marker: str, author: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """The newest comment whose body starts with marker, written by author when given. A comment that only quotes
        the marker (a pasted log) never matches."""
        raise NotImplementedError

    def comment_revisions(self, repo: str, comment_id: int) -> List[Dict[str, str]]:
        raise NotImplementedError

    def write_identities(self, repo: str) -> List[Dict[str, str]]:
        raise NotImplementedError

    def push_actor(self, repo: str, sha: str) -> Optional[str]:
        raise NotImplementedError

    def open_issue(self, repo: str, title: str, body: str, labels: Optional[List[str]] = None) -> int:
        raise NotImplementedError

    def find_issue(self, repo: str, title: Optional[str], authors: Optional[List[str]] = None,
                   label: Optional[str] = None) -> Optional[int]:
        """The open issue with exactly this title (any title when None), opened by one of authors and carrying label,
        when given, or None."""
        raise NotImplementedError

    def list_comments(self, repo: str, number: int) -> List[Dict[str, Any]]:
        """Every comment on an issue or PR, oldest first: {id, author, body, created_at (epoch s), edited (bool)}."""
        raise NotImplementedError

    def add_comment(self, repo: str, number: int, body: str) -> int:
        raise NotImplementedError

    def list_tags(self, repo: str, prefix: str) -> List[str]:
        """Names of the repo's tags that start with prefix."""
        raise NotImplementedError

    def create_tag(self, repo: str, name: str, sha: str) -> None:
        """Create tag `name` at sha; fails if the tag exists."""
        raise NotImplementedError

    def clone_url(self, repo: str) -> str:
        raise NotImplementedError

    def evidence_files(self, pr: Dict[str, Any], commit: str, features: List[str]) -> Dict[str, bytes]:
        """Read only the current evidence on the PR's head repository. Never follow URLs in comments."""
        raise NotImplementedError

    def git_env(self) -> Dict[str, str]:
        """Environment for git commands that push as this identity."""
        return {}


@contextlib.contextmanager
def _locked_state(path: str) -> Iterator[Dict[str, Any]]:
    with open(path + ".lock", "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = {}
        if os.path.exists(path):
            with open(path) as handle:
                state = json.load(handle)
        for key, default in (("repos", {}), ("prs", []), ("reviews", []), ("comments", []), ("issues", []), ("pushes", {}), ("next", 1)):
            state.setdefault(key, default)
        yield state
        tmp = path + ".tmp"
        with open(tmp, "w") as handle:
            json.dump(state, handle, indent=1, sort_keys=True)
        os.replace(tmp, path)


def same_login(first: str, second: str) -> bool:
    """GitHub shows an App's comments as "<slug>[bot]"; the App may know itself by either name."""
    return first.lower().replace("[bot]", "") == second.lower().replace("[bot]", "")


def starts_with_marker(body: Optional[str], marker: str) -> bool:
    return (body or "").lstrip().startswith(marker)


class FakeGitHub(GitHub):
    def __init__(self, state_path: str, login: str):
        self.path = state_path
        self.login = login

    def _repo(self, state: Dict[str, Any], repo: str) -> Dict[str, Any]:
        if repo not in state["repos"]:
            raise errors.KitError("fake GitHub has no repo %s" % repo)
        return state["repos"][repo]

    def clone_url(self, repo: str) -> str:
        with _locked_state(self.path) as state:
            return self._repo(state, repo)["path"]

    def evidence_files(self, pr: Dict[str, Any], commit: str, features: List[str]) -> Dict[str, bytes]:
        from kit import proofs
        repo = pr.get("head_repo_path")
        if not repo or gitutil.rev(proofs.evidence_ref(pr["number"]), cwd=repo) != commit:
            return {}
        return proofs.published_captures(repo, commit, features)

    def git_env(self) -> Dict[str, str]:
        return {"KIT_FAKE_PUSHER": self.login}

    def _refresh(self, state: Dict[str, Any], pr: Dict[str, Any]) -> None:
        base_path = self._repo(state, pr["repo"])["path"]
        pr["base_sha"] = gitutil.rev("refs/heads/" + pr["base"], cwd=base_path)
        ref = "refs/pull/%d/head" % pr["number"]
        proc = gitutil.run(["fetch", "-q", "--no-tags", pr["head_repo_path"], "+refs/heads/%s:%s" % (pr["head_ref"], ref)],
                           cwd=base_path, check=False, env={"KIT_FAKE_PUSHER": "github"})
        if proc.returncode == 0:
            pr["head_sha"] = gitutil.run(["rev-parse", ref], cwd=base_path, check=False).stdout.strip()

    def list_open_prs(self, repo: str) -> List[Dict[str, Any]]:
        with _locked_state(self.path) as state:
            prs = [p for p in state["prs"] if p["repo"] == repo and p["state"] == "open"]
            for pr in prs:
                self._refresh(state, pr)
            return [dict(p) for p in prs]

    def get_pr(self, repo: str, number: int) -> Dict[str, Any]:
        with _locked_state(self.path) as state:
            for pr in state["prs"]:
                if pr["repo"] == repo and pr["number"] == number:
                    if pr["state"] == "open":
                        self._refresh(state, pr)
                    return dict(pr)
        raise errors.KitError("no PR #%d in %s" % (number, repo))

    def closed_branch(self, repo: str, branch: str) -> bool:
        with _locked_state(self.path) as state:
            return any(p["repo"] == repo and p["head_ref"] == branch and p["state"] != "open" for p in state["prs"])

    def find_pr(self, repo: str, head_ref: str) -> Optional[Dict[str, Any]]:
        with _locked_state(self.path) as state:
            for pr in state["prs"]:
                if pr["repo"] == repo and pr["head_ref"] == head_ref.split(":")[-1] and pr["state"] == "open":
                    return dict(pr)
        return None

    def create_pr(self, repo: str, head: str, base: str, title: str, body: str) -> int:
        owner, _, branch = head.rpartition(":")
        with _locked_state(self.path) as state:
            forks = state.get("forks", {})
            head_repo = forks.get("%s:%s" % (owner or self.login, repo)) or self._repo(state, repo)["path"]
            number = state["next"]
            state["next"] += 1
            pr = {"repo": repo, "number": number, "title": title, "body": body, "author": self.login, "head_ref": branch,
                  "head_repo_path": head_repo, "head_sha": "", "base": base, "state": "open", "labels": [],
                  "created_at": time.time(), "url": "fake://%s/pull/%d" % (repo, number)}
            state["prs"].append(pr)
            self._refresh(state, pr)
            if not pr["head_sha"]:
                raise errors.KitError("fake GitHub: branch %s not found in %s" % (branch, head_repo))
            return number

    def update_pr(self, repo: str, number: int, title: Optional[str] = None, body: Optional[str] = None) -> None:
        with _locked_state(self.path) as state:
            for pr in state["prs"]:
                if pr["repo"] == repo and pr["number"] == number:
                    if title is not None:
                        pr["title"] = title
                    if body is not None:
                        pr["body"] = body

    def close_pr(self, repo: str, number: int, merged: bool = False) -> None:
        with _locked_state(self.path) as state:
            for pr in state["prs"]:
                if pr["repo"] == repo and pr["number"] == number:
                    pr["state"] = "merged" if merged else "closed"

    def reviews(self, repo: str, number: int) -> List[Dict[str, Any]]:
        with _locked_state(self.path) as state:
            return [dict(r) for r in state["reviews"] if r["repo"] == repo and r["number"] == number]

    def add_review(self, repo: str, number: int, state_name: str, commit_id: str, body: str = "") -> None:
        with _locked_state(self.path) as state:
            state["reviews"].append({"repo": repo, "number": number, "user": self.login, "state": state_name, "commit_id": commit_id,
                                     "body": body, "id": len(state["reviews"]) + 1, "submitted_at": time.time()})

    def find_comment(self, repo: str, number: int, marker: str, author: Optional[str] = None) -> Optional[Dict[str, Any]]:
        with _locked_state(self.path) as state:
            found = self._find(state, repo, number, marker, author)
            return {"id": found["id"], "author": found["author"], "body": found["revisions"][-1]["body"]} if found else None

    def _find(self, state: Dict[str, Any], repo: str, number: int, marker: str, author: Optional[str]) -> Optional[Dict[str, Any]]:
        found = None
        for comment in state["comments"]:
            if comment["repo"] == repo and comment["number"] == number and starts_with_marker(comment["revisions"][-1]["body"], marker) \
                    and (author is None or same_login(comment["author"], author)):
                found = comment
        return found

    def edit_own_comment(self, repo: str, comment_id: int, body: str) -> None:
        self.edit_comment(comment_id, body)

    def edit_comment(self, comment_id: int, body: str) -> None:
        """Anyone with access editing a comment (the Owner ticking a box, or someone else trying to)."""
        with _locked_state(self.path) as state:
            for comment in state["comments"]:
                if comment["id"] == comment_id:
                    comment["revisions"].append({"editor": self.login, "body": body})

    def comment_revisions(self, repo: str, comment_id: int) -> List[Dict[str, str]]:
        with _locked_state(self.path) as state:
            for comment in state["comments"]:
                if comment["id"] == comment_id:
                    return [dict(r) for r in comment["revisions"]]
        return []

    def write_identities(self, repo: str) -> List[Dict[str, str]]:
        with _locked_state(self.path) as state:
            data = self._repo(state, repo)
            found = []
            for person in data.get("collaborators", []):
                if person.get("permission") in ("admin", "maintain", "write"):
                    found.append({"kind": "user", "name": person["login"], "permission": person["permission"]})
            for key in data.get("deploy_keys", []):
                if not key.get("read_only", True):
                    found.append({"kind": "deploy key", "name": key["title"], "permission": "write"})
            for app in data.get("apps", []):
                if app.get("permissions", {}).get("contents") == "write":
                    found.append({"kind": "app", "name": app["slug"] + APP_SUFFIX, "permission": "write"})
            return found

    def push_actor(self, repo: str, sha: str) -> Optional[str]:
        with _locked_state(self.path) as state:
            if sha in state["pushes"]:
                return state["pushes"][sha]
            log = os.path.join(self._repo(state, repo)["path"], "kit-pushes.log")
        actor = None
        if os.path.exists(log):
            for line in open(log):
                parts = line.split()
                if len(parts) == 2 and parts[0] == sha:
                    actor = parts[1]
        return actor

    def open_issue(self, repo: str, title: str, body: str, labels: Optional[List[str]] = None) -> int:
        with _locked_state(self.path) as state:
            number = state["next"]
            state["next"] += 1
            state["issues"].append({"repo": repo, "number": number, "title": title, "body": body, "author": self.login,
                                    "state": "open", "labels": list(labels or [])})
            return number

    def find_issue(self, repo: str, title: Optional[str], authors: Optional[List[str]] = None,
                   label: Optional[str] = None) -> Optional[int]:
        with _locked_state(self.path) as state:
            for issue in state["issues"]:
                if issue["repo"] == repo and (title is None or issue["title"] == title) and issue.get("state", "open") == "open" \
                        and (authors is None or issue.get("author") in authors) and (label is None or label in issue.get("labels", [])):
                    return issue["number"]
        return None

    def list_comments(self, repo: str, number: int) -> List[Dict[str, Any]]:
        with _locked_state(self.path) as state:
            return [{"id": c["id"], "author": c["author"], "body": c["revisions"][-1]["body"],
                     "created_at": c.get("created_at", 0.0), "edited": len(c["revisions"]) > 1}
                    for c in state["comments"] if c["repo"] == repo and c["number"] == number]

    def add_comment(self, repo: str, number: int, body: str) -> int:
        with _locked_state(self.path) as state:
            comment_id = state["next"]
            state["next"] += 1
            state["comments"].append({"id": comment_id, "repo": repo, "number": number, "author": self.login,
                                      "created_at": time.time(), "revisions": [{"editor": self.login, "body": body}]})
            return comment_id

    def list_tags(self, repo: str, prefix: str) -> List[str]:
        return gitutil.out(["for-each-ref", "--format=%(refname:strip=2)", "refs/tags/" + prefix + "*"], cwd=self.clone_url(repo)).split()

    def create_tag(self, repo: str, name: str, sha: str) -> None:
        proc = gitutil.run(["update-ref", "refs/tags/" + name, sha, "0" * 40], cwd=self.clone_url(repo), check=False)
        if proc.returncode != 0:
            raise errors.KitError("GitHub refused to create tag %s: %s" % (name, proc.stderr.strip()))


class RealGitHub(GitHub):
    """REST/GraphQL client. Tokens are held in memory only and never printed."""

    def __init__(self, token_source, login: str, api: str = "https://api.github.com"):
        self._token_source = token_source
        self._token: Optional[str] = None
        self._token_until = 0.0
        self._login = login
        self.api = api.rstrip("/")

    @property
    def login(self) -> str:
        """The account the token belongs to; looked up once with GET /user when the host config does not name it."""
        if not self._login:
            self._login = self._call("GET", "/user")["login"]
        return self._login

    @login.setter
    def login(self, value: str) -> None:
        self._login = value

    def _auth(self) -> str:
        if self._token is None or time.time() > self._token_until - 300:
            self._token, self._token_until = self._token_source()
        return self._token

    def evidence_files(self, pr: Dict[str, Any], commit: str, features: List[str]) -> Dict[str, bytes]:
        """GitHub serves just the tip tree and selected blobs. No fork history enters the Runner clone."""
        from kit import proofs
        if not pr.get("head_repo"):
            return {}
        base = "/repos/%s/git/" % pr["head_repo"]
        ref = proofs.evidence_ref(pr["number"])
        try:
            tip = self._call("GET", base + "ref/" + ref[len("refs/"):], limit=8192)
        except appaccess.NotFound:
            if pr.get("private") and pr["head_repo"] != pr["repo"]:
                try:
                    self._call("GET", "/repos/" + pr["head_repo"])
                except appaccess.NotFound:
                    raise ForkUnavailable("Private fork unavailable")
            raise
        if tip["ref"] != ref or tip["object"]["type"] != "commit" or tip["object"]["sha"] != commit:
            return {}
        return self.evidence_snapshot(pr["head_repo"], commit, features)

    def evidence_snapshot(self, repo: str, commit: str, features: List[str]) -> Dict[str, bytes]:
        """Only read the selected files at a fixed commit, with the same limits for either repository."""
        from kit import proofs
        base = "/repos/%s/git/" % repo
        listing = self._call("GET", base + "trees/" + commit + "?recursive=1", limit=6 * 1024 * 1024)
        if listing["truncated"] is not False:
            return {}

        def read_blob(sha, size):
            return self._call("GET", base + "blobs/" + sha, limit=size, raw_bytes=True)

        entries = ((item["path"], item["mode"], item["type"], item["sha"], item.get("size", 0))
                   for item in listing["tree"])
        return proofs.read_captures({proofs.evidence_folder(name) for name in features}, entries, read_blob)

    def _call(self, method: str, path: str, data: Optional[Dict[str, Any]] = None,
              limit: Optional[int] = None, raw_bytes: bool = False) -> Any:
        url = path if path.startswith("http") else self.api + path
        body = json.dumps(data).encode() if data is not None else None
        request = urllib.request.Request(url, data=body, method=method, headers={
            "Authorization": "Bearer " + self._auth(), "Accept": "application/vnd.github.raw" if raw_bytes else "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "dev-kit-2"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read() if limit is None else response.read(limit + 1)
                if limit is not None and len(raw) > limit:
                    raise errors.KitError("GitHub response exceeds the evidence limit")
        except urllib.error.HTTPError as exc:
            failure = appaccess.NotFound if exc.code == 404 else errors.KitError
            raise failure("GitHub %s %s failed: HTTP %d" % (method, path.split("?")[0], exc.code))
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            raise errors.KitError("GitHub %s %s failed: %s" % (method, path.split("?")[0], getattr(exc, "reason", exc)))
        if raw_bytes:
            return raw
        return json.loads(raw) if raw else None

    def _pages(self, path: str) -> List[Any]:
        items, page = [], 1
        while True:
            sep = "&" if "?" in path else "?"
            chunk = self._call("GET", "%s%sper_page=100&page=%d" % (path, sep, page))
            items += chunk
            if len(chunk) < 100:
                return items
            page += 1

    @staticmethod
    def _pr(raw: Dict[str, Any]) -> Dict[str, Any]:
        return {"number": raw["number"], "title": raw["title"], "body": raw.get("body") or "", "author": raw["user"]["login"],
                "head_repo": (raw["head"].get("repo") or {}).get("full_name"),
                "head_sha": raw["head"]["sha"], "head_ref": raw["head"]["ref"], "base": raw["base"]["ref"],
                "base_sha": raw["base"]["sha"], "repo": raw["base"]["repo"]["full_name"],
                "private": raw["base"]["repo"].get("private") is True,
                "labels": [l["name"] for l in raw.get("labels", [])], "created_at": raw["created_at"], "url": raw["html_url"],
                "state": "merged" if raw.get("merged_at") else raw["state"]}

    def list_open_prs(self, repo: str) -> List[Dict[str, Any]]:
        return [self._pr(p) for p in self._pages("/repos/%s/pulls?state=open&sort=created&direction=asc" % repo)]

    def get_pr(self, repo: str, number: int) -> Dict[str, Any]:
        return self._pr(self._call("GET", "/repos/%s/pulls/%d" % (repo, number)))

    def closed_branch(self, repo: str, branch: str) -> bool:
        head = urllib.parse.quote(repo.split("/")[0] + ":" + branch)
        return bool(self._call("GET", "/repos/%s/pulls?state=closed&head=%s" % (repo, head)))

    def find_pr(self, repo: str, head_ref: str) -> Optional[Dict[str, Any]]:
        owner, _, branch = head_ref.rpartition(":")
        head = "%s:%s" % (owner or repo.split("/")[0], branch)
        found = self._call("GET", "/repos/%s/pulls?state=open&head=%s" % (repo, urllib.parse.quote(head)))
        found = [pr for pr in found or [] if (pr.get("head") or {}).get("ref") == branch]
        return self._pr(found[0]) if found else None

    def create_pr(self, repo: str, head: str, base: str, title: str, body: str) -> int:
        return self._call("POST", "/repos/%s/pulls" % repo, {"head": head, "base": base, "title": title, "body": body})["number"]

    def update_pr(self, repo: str, number: int, title: Optional[str] = None, body: Optional[str] = None) -> None:
        data = {k: v for k, v in (("title", title), ("body", body)) if v is not None}
        self._call("PATCH", "/repos/%s/pulls/%d" % (repo, number), data)

    def reviews(self, repo: str, number: int) -> List[Dict[str, Any]]:
        return [{"id": r["id"], "user": r["user"]["login"], "state": r["state"], "commit_id": r["commit_id"], "body": r.get("body") or "",
                 "submitted_at": calendar.timegm(time.strptime(r["submitted_at"], "%Y-%m-%dT%H:%M:%SZ")) if r.get("submitted_at") else 0.0}
                for r in self._pages("/repos/%s/pulls/%d/reviews" % (repo, number))]

    def find_comment(self, repo: str, number: int, marker: str, author: Optional[str] = None) -> Optional[Dict[str, Any]]:
        found = None
        for comment in self._pages("/repos/%s/issues/%d/comments" % (repo, number)):
            if starts_with_marker(comment.get("body"), marker) and (author is None or same_login(comment["user"]["login"], author)):
                found = {"id": comment["id"], "node_id": comment["node_id"], "author": comment["user"]["login"], "body": comment["body"]}
        return found

    def edit_own_comment(self, repo: str, comment_id: int, body: str) -> None:
        self._call("PATCH", "/repos/%s/issues/comments/%d" % (repo, comment_id), {"body": body})

    def comment_revisions(self, repo: str, comment_id: int) -> List[Dict[str, str]]:
        comment = self._call("GET", "/repos/%s/issues/comments/%d" % (repo, comment_id))
        query = ("query($id:ID!){node(id:$id){... on IssueComment{userContentEdits(first:100){"
                 "pageInfo{hasNextPage} nodes{editor{__typename login ... on Bot{id}} diff editedAt}}}}}")
        data = self._call("POST", "/graphql", {"query": query, "variables": {"id": comment["node_id"]}})
        history = ((data.get("data") or {}).get("node") or {}).get("userContentEdits") or {}
        edits = history.get("nodes")
        if (data.get("errors") or (history.get("pageInfo") or {}).get("hasNextPage") is not False
                or not isinstance(edits, list) or any(not edit or not edit.get("editedAt") for edit in edits)):
            return [{"editor": "", "body": ""}]
        author = comment["user"]
        if not edits:
            editor = author["login"] if comment["updated_at"] == comment["created_at"] else ""
            return [{"editor": editor, "body": comment["body"]}]

        def editor_login(editor):
            """GraphQL omits the REST [bot] suffix. Only the same GitHub Bot node is a self-edit."""
            if editor.get("__typename") == "Bot":
                if author.get("type") == "Bot" and editor.get("id") and editor["id"] == author.get("node_id"):
                    return author["login"]
                return ""
            return editor.get("login", "") if editor.get("__typename") == "User" else ""

        return [{"editor": editor_login(edit.get("editor") or {}), "body": edit["diff"] or ""}
                for edit in sorted(edits, key=lambda e: e["editedAt"])]

    def write_identities(self, repo: str) -> List[Dict[str, str]]:
        found = []
        for person in self._pages("/repos/%s/collaborators?affiliation=all" % repo):
            perms = person.get("permissions", {})
            level = "admin" if perms.get("admin") else "maintain" if perms.get("maintain") else "write" if perms.get("push") else ""
            if level:
                found.append({"kind": "user", "name": person["login"], "permission": level})
        for team in self._pages("/repos/%s/teams" % repo):
            if team.get("permission") in ("admin", "maintain", "push"):
                found.append({"kind": "team", "name": team["slug"], "permission": team["permission"]})
        for key in self._pages("/repos/%s/keys" % repo):
            if not key.get("read_only", True):
                found.append({"kind": "deploy key", "name": key["title"], "permission": "write"})
        try:
            found.extend(appaccess.writers(self, repo, APP_SUFFIX))
        except appaccess.UNAVAILABLE as exc:
            reason = str(exc) if isinstance(exc, errors.KitError) else "incomplete GitHub data"
            found.append(dict(kind="audit", name="installations", permission="unverified: " + reason))
        return found

    def push_actor(self, repo: str, sha: str) -> Optional[str]:
        for activity in self._call("GET", "/repos/%s/activity?activity_type=push&per_page=100" % repo):
            if activity.get("after") == sha:
                return (activity.get("actor") or {}).get("login")
        return None

    def open_issue(self, repo: str, title: str, body: str, labels: Optional[List[str]] = None) -> int:
        data: Dict[str, Any] = {"title": title, "body": body}
        if labels:
            data["labels"] = list(labels)
        return self._call("POST", "/repos/%s/issues" % repo, data)["number"]

    def find_issue(self, repo: str, title: Optional[str], authors: Optional[List[str]] = None,
                   label: Optional[str] = None) -> Optional[int]:
        query = "&labels=%s" % urllib.parse.quote(label, safe="") if label else ""
        for issue in self._pages("/repos/%s/issues?state=open%s" % (repo, query)):
            names = [label_row.get("name") for label_row in issue.get("labels", []) if isinstance(label_row, dict)]
            if (title is None or issue.get("title") == title) and "pull_request" not in issue \
                    and (authors is None or (issue.get("user") or {}).get("login") in authors) \
                    and (label is None or label in names):
                return issue["number"]
        return None

    def list_comments(self, repo: str, number: int) -> List[Dict[str, Any]]:
        out = []
        for c in self._pages("/repos/%s/issues/%d/comments" % (repo, number)):
            stamp = calendar.timegm(time.strptime(c["created_at"], "%Y-%m-%dT%H:%M:%SZ"))
            out.append({"id": c["id"], "author": c["user"]["login"], "body": c.get("body") or "", "created_at": stamp,
                        "edited": c.get("updated_at") != c["created_at"]})
        return out

    def add_comment(self, repo: str, number: int, body: str) -> int:
        return self._call("POST", "/repos/%s/issues/%d/comments" % (repo, number), {"body": body})["id"]

    def list_tags(self, repo: str, prefix: str) -> List[str]:
        refs = self._call("GET", "/repos/%s/git/matching-refs/tags/%s" % (repo, urllib.parse.quote(prefix))) or []
        return [r["ref"][len("refs/tags/"):] for r in refs]

    def create_tag(self, repo: str, name: str, sha: str) -> None:
        self._call("POST", "/repos/%s/git/refs" % repo, {"ref": "refs/tags/" + name, "sha": sha})

    def clone_url(self, repo: str) -> str:
        return "https://github.com/%s.git" % repo

    def git_env(self) -> Dict[str, str]:
        login = self.login
        if not login:
            raise errors.KitError("no GitHub login to push as: name it with agent-login in the host config")
        user = "x-access-token" if login.endswith(APP_SUFFIX) else login
        header = "AUTHORIZATION: basic " + base64.b64encode((user + ":" + self._auth()).encode()).decode()
        return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader", "GIT_CONFIG_VALUE_0": header}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def app_jwt(app_id: str, key_path: str) -> str:
    """A 9-minute JWT that proves the App's identity (RS256, signed with openssl)."""
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    payload = _b64url(json.dumps({"iat": now - 60, "exp": now + 540, "iss": app_id}).encode())
    signing_input = ("%s.%s" % (header, payload)).encode()
    proc = subprocess.run(["openssl", "dgst", "-sha256", "-sign", key_path], input=signing_input, capture_output=True)
    if proc.returncode != 0:
        raise errors.KitError("could not sign the GitHub App token request with %s" % key_path)
    return signing_input.decode() + "." + _b64url(proc.stdout)


def app_token_source(app_id: str, installation_id: str, key_path: str, api: str = "https://api.github.com"):
    """Swap the App's private key for a 1-hour installation token (RS256 JWT signed with openssl)."""
    def mint():
        jwt = app_jwt(app_id, key_path)
        request = urllib.request.Request("%s/app/installations/%s/access_tokens" % (api, installation_id), data=b"{}", method="POST",
                                         headers={"Authorization": "Bearer " + jwt, "Accept": "application/vnd.github+json",
                                                  "User-Agent": "dev-kit-2"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                token = json.loads(response.read())["token"]
        except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
            raise errors.KitError("could not get a Gatekeeper App token from GitHub: %s" % getattr(exc, "reason", exc))
        return token, time.time() + 3600
    return mint


AGENT_TOKEN_VAR = "KIT_AGENT_GITHUB_TOKEN"
AMBIENT_TOKEN_VARS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
AGENT_TOKEN_VARS = (AGENT_TOKEN_VAR,) + AMBIENT_TOKEN_VARS


AGENT_TOKEN_FILE = "~/.config/kit/agent-token"


def agent_token_file() -> str:
    """The token `kit agent setup` saved for this OS user, if any: only a file this user owns that nobody else can read."""
    path = os.path.expanduser(AGENT_TOKEN_FILE)
    try:
        with open(path, encoding="utf-8") as handle:
            info = os.fstat(handle.fileno())
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise errors.KitError("%s must belong to you with mode 600 (chmod 600 %s)" % (path, path))
            return handle.read().strip()
    except OSError:
        return ""


def gh_token_source(allow_gh: bool = True):
    """The Agent's token: KIT_AGENT_GITHUB_TOKEN, else the token file `kit agent setup` wrote, else the `gh` login.
    Ambient GH_TOKEN / GITHUB_TOKEN never count (they may be the Owner's or CI's), not even through `gh`, which would
    otherwise prefer them over its stored login."""
    def read():
        if os.environ.get(AGENT_TOKEN_VAR, "").strip():
            return os.environ[AGENT_TOKEN_VAR].strip(), time.time() + 3600
        saved = agent_token_file()
        if saved:
            return saved, time.time() + 3600
        if not allow_gh:
            raise errors.KitError("no saved agent token")
        env = {k: v for k, v in os.environ.items() if k not in AMBIENT_TOKEN_VARS}
        try:
            proc = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, env=env)
        except OSError:
            raise errors.KitError("no GitHub login for the agent. Run: export KIT_AGENT_GITHUB_TOKEN=<the Agent account's token>, then the same command again")
        if proc.returncode != 0 or not proc.stdout.strip():
            raise errors.KitError("no GitHub login for the agent. Run `gh auth login` as the Agent account (or export KIT_AGENT_GITHUB_TOKEN=<token>), then the same command again")
        return proc.stdout.strip(), time.time() + 3600
    return read


def for_role(role: str, host: Optional[Dict[str, str]] = None) -> GitHub:
    """The GitHub identity for a role: `gatekeeper` (the App) or `agent` (the Agent account: an env token or its gh login)."""
    fake = os.environ.get("KIT_GITHUB_FAKE")
    if fake:
        login = os.environ.get("KIT_GITHUB_ACTOR") or ("kit-gatekeeper" + APP_SUFFIX if role == "gatekeeper" else "agent")
        return FakeGitHub(fake, login)
    host = host or {}
    if role == "gatekeeper":
        needed = ("app-id", "installation-id", "app-key")
        if not all(host.get(k) for k in needed):
            raise errors.KitError("the Gatekeeper App is not set up on this host. Create it with `sudo python3 kit.pyz app create --org <org>`, "
                                  "then run `sudo python3 kit.pyz host set-app --app-id <id> --installation-id <id>` (docs/setup/github-app.md)")
        return RealGitHub(app_token_source(host["app-id"], host["installation-id"], host["app-key"]),
                          host.get("app-slug", "kit-gatekeeper") + APP_SUFFIX)
    return RealGitHub(gh_token_source(), host.get("agent-login", ""))


def blob_url(repo: str, commit: str, path: str) -> str:
    """A link GitHub renders for people who can read the repo (pictures show inline in a PR comment)."""
    return "https://github.com/%s/blob/%s/%s?raw=true" % (repo, commit, "/".join(p for p in path.split("/") if p))


def tree_url(repo: str, commit: str) -> str:
    return "https://github.com/%s/tree/%s" % (repo, commit)
