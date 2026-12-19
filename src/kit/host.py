"""The Runner host's own config: users, repos, the Gatekeeper App, the signing key, main clones.

One file in the kit-settings row syntax: KIT_HOST_CONFIG, else /etc/kit/host, else ~/.config/kit/host. It lives on the
host only, never in a repo. Example:

    users    runner=kit-runner gatekeeper=kit-gatekeeper reviewer=kit-reviewer
    repo     my-org/my-app target=main
    github   app-id=12345 installation-id=678 app-key=/Users/kit-gatekeeper/.kit/gatekeeper-app.pem app-slug=kit-gatekeeper
    signing  key=/Users/kit-gatekeeper/.kit/signing/kit_signing_ed25519
    main-clone path=~/Projects/my-app
    runner   mode=same-user     # development and tests only: PR code runs as the gatekeeper user, no separation
    releases source=https://github.com/my-org/dev-kit-2/releases/download
    queue    heavy slots=2      # full checks at once (default: one per 6 cores, 1 to 3); `queue standard slots=N` too
"""
import getpass
import os
from typing import Dict, List

from kit.settings import Row, parse_rows

DEFAULT_PATHS = ["/etc/kit/host", "~/.config/kit/host"]
DEFAULT_USERS = {"runner": "kit-runner", "gatekeeper": "kit-gatekeeper", "reviewer": "kit-reviewer"}


def config_path() -> str:
    explicit = os.environ.get("KIT_HOST_CONFIG")
    if explicit:
        return explicit
    for path in DEFAULT_PATHS:
        full = os.path.expanduser(path)
        if os.path.isfile(full):
            return full
    return os.path.expanduser(DEFAULT_PATHS[-1])


class Host:
    def __init__(self, rows: List[Row]):
        self.rows = rows

    def row(self, kind: str) -> Dict[str, str]:
        for row in self.rows:
            if row.kind == kind:
                return row.opts
        return {}

    def users(self) -> Dict[str, str]:
        found = dict(DEFAULT_USERS)
        found.update(self.row("users"))
        return found

    def repos(self) -> List[Row]:
        return [row for row in self.rows if row.kind == "repo"]

    def main_clones(self) -> List[str]:
        return [os.path.realpath(os.path.expanduser(row.opts.get("path", ""))) for row in self.rows
                if row.kind == "main-clone" and row.opts.get("path")]

    def github(self) -> Dict[str, str]:
        return self.row("github")

    def signing_key(self) -> str:
        return os.path.expanduser(self.row("signing").get("key", "~/.kit/signing/kit_signing_ed25519"))

    def state_dir(self) -> str:
        return os.path.expanduser(self.row("state").get("dir", "~/.kit/state"))

    def releases(self) -> str:
        return self.row("releases").get("source", "")

    def name(self) -> str:
        """This Runner host's name: the one its certificates carry and kit.lock lists its key under."""
        return self.row("host").get("name", "default")

    def role_of_current_user(self) -> str:
        me = getpass.getuser()
        for role, name in self.users().items():
            if name == me:
                return role
        return "owner-or-agent"


def load() -> Host:
    path = config_path()
    if not os.path.isfile(path):
        return Host([])
    with open(path, encoding="utf-8") as handle:
        return Host(parse_rows(handle.read(), os.path.basename(path)))
