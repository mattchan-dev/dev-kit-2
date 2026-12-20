# Plan: one-command setup

Status: approved by the Owner (Dec 18, as one PR; Dec 20, with the release-8 host-setup fixes and the feature tour).

## Why

Setting up a new person or machine took about 24 steps by hand: org settings, the Agent's account, token, fork and clone, the Gatekeeper App and its installation id, rulesets, OS users, the WSL2 Windows side, the host key PR, the reviewer login, and after each release a long curl and sha256 line for the launcher. Updating the hosts to release-8 showed three of them at their worst. `kit host check` printed no install line until the poll had seen the new pin, and its line needed gh, which the WSL2 host does not have. The agent's main clone was hard to find among old worktrees. And `kit watch install` under `sudo -iu` failed both of its systemctl calls but still reported done.

## What changes

1. `kit setup status`: every piece on this machine, its repos and GitHub, as ok / missing / unknown, with the next command for each.
2. The App finishes its own setup: `kit app create` waits for the install and fills the host's `github` row; `kit app add-key` for another host; `kit github protect` (the Owner's gh login) makes or fixes rulesets, only ever adding to them.
3. Agent and host: `kit host setup --with-agent`; `kit agent setup` (token saved 600 and checked against the `role agent` row, fork, one main clone in `~/kit-repos/<repo>`); `kit lock add-host` and `kit host join` (the host key PR opened by the Agent); the WSL2 Windows side as one PowerShell script; `kit reviewer setup`; `kit watch install` turns on linger or fails loudly.
4. `install.sh` attached to each release by the publish step, with its sha256 inside; guided `kit setup` for a host, an agent or a project.
5. Feature tour: `kit install` ends with one sentence per optional feature and a yes/no; each yes is a `kit-settings` line in the install PR; `kit setup features` repeats it.
6. Launcher: `kit host check` always prints where the launcher stands; `sudo kit host update-launcher` copies the pinned kit from the poll's clone under the same rules as the install line (no download, no gh); the by-hand line uses curl.

## Not doing

Docker as the main path: the Mac is the iOS host and Docker on a Mac runs no Xcode, and separating the roles in containers would give the gatekeeper the Docker socket, which is root. Maybe later: a try-it compose file against the fake GitHub.

## Owner-only

One `feature` row, "one-command setup", proof `tests/proofs/easy_setup.py`.
