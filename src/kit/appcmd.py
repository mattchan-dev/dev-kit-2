"""`kit app create` (the Gatekeeper GitHub App, by GitHub's App manifest flow) and `kit host set-app`.

kit app create serves a one-page form on 127.0.0.1 that posts the App's manifest to GitHub's "new App" page for the
org. The Owner (an org owner, signed in to GitHub in the browser) clicks "Create GitHub App"; GitHub redirects back to
127.0.0.1 with a one-time code; the kit trades the code for the App's id and private key (POST /app-manifests/{code}/
conversions, no token needed) and writes the key straight to the gatekeeper user's file with mode 0600. The key is
never printed, logged or put in a repo. Docs: docs/setup/github-app.md.
"""
import html
import http.server
import json
import os
import pwd
import secrets
import shutil
import sys
import threading
import urllib.parse
import urllib.request
import webbrowser
from typing import Any, Dict, Optional, Tuple

from kit import errors, host as hostmod
from kit.cli import command, opt

# APPENDIX, Before release 1, step 8. Issues is a Repository permission (not "Issue types" or "Issue fields").
PERMISSIONS = {"contents": "write", "workflows": "write", "pull_requests": "write", "issues": "write", "checks": "write",
               "administration": "read", "metadata": "read", "members": "read", "organization_administration": "read"}


def manifest(org: str, name: str, redirect: str) -> Dict[str, Any]:
    return {"name": name, "url": "https://github.com/%s" % org, "redirect_url": redirect, "public": False,
            "hook_attributes": {"url": "https://example.invalid/kit-no-webhook", "active": False},
            "default_permissions": dict(PERMISSIONS), "default_events": [],
            "description": "dev-kit Gatekeeper: comments on PRs, signs off checks and merges certified trees."}


def form_page(action: str, data: Dict[str, Any]) -> str:
    return ("<!doctype html><meta charset=utf-8><title>kit app create</title>"
            "<p>Sending the App manifest to GitHub...</p>"
            "<form id=f method=post action='%s'><input type=hidden name=manifest value='%s'>"
            "<button>Continue to GitHub</button></form><script>document.getElementById('f').submit()</script>"
            % (html.escape(action, quote=True), html.escape(json.dumps(data), quote=True)))


def convert(api: str, code: str) -> Dict[str, Any]:
    req = urllib.request.Request("%s/app-manifests/%s/conversions" % (api.rstrip("/"), urllib.parse.quote(code)), data=b"",
                                 method="POST", headers={"Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raise errors.KitError("GitHub refused the manifest code (%d); the code works once and for an hour: run "
                              "`kit app create` again" % exc.code)


def check_writable(path: str, force: bool) -> None:
    """Fail before GitHub's one-time code is spent: the key must have somewhere to go."""
    if os.path.lexists(path) and not force:
        raise errors.KitError("%s already exists; it may be the key of a live App. Pass --force to replace it" % path)
    folder = os.path.dirname(path) or "."
    while folder and not os.path.exists(folder):
        folder = os.path.dirname(folder)
    if not os.access(folder or ".", os.W_OK | os.X_OK):
        raise errors.NeedsUser("cannot write in %s (or pass another --key-path)" % (folder or "."))


def write_key(path: str, pem: str, owner: Optional[Tuple[int, int]] = None, force: bool = False, harden_folder: bool = False) -> None:
    """Save the key with mode 0600. The key's folder is set to 0700 (and owned by `owner`) only when this call made it,
    or when harden_folder says it is the gatekeeper's own ~/.kit; any other existing folder (/tmp, /etc/kit) is left alone."""
    if os.path.lexists(path) and not force:
        raise errors.KitError("%s already exists; pass --force to replace it" % path)
    folder = os.path.dirname(path) or "."
    created = not os.path.isdir(folder)
    if created:
        os.makedirs(os.path.dirname(folder) or ".", exist_ok=True)
        os.mkdir(folder, 0o700)
    if created or harden_folder:
        os.chmod(folder, 0o700)
        if owner:
            os.chown(folder, owner[0], owner[1])
    temp = path + ".new"
    if os.path.lexists(temp):
        os.unlink(temp)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w") as handle:
            os.fchmod(handle.fileno(), 0o600)
            if owner:
                os.fchown(handle.fileno(), owner[0], owner[1])
            handle.write(pem)
        os.replace(temp, path)
    except BaseException:
        if os.path.lexists(temp):
            os.unlink(temp)
        raise


def gatekeeper_entry() -> Optional["pwd.struct_passwd"]:
    try:
        return pwd.getpwnam(hostmod.load().users()["gatekeeper"])
    except KeyError:
        return None


def default_key_path() -> str:
    configured = hostmod.load().github().get("app-key")
    if configured:
        return configured
    entry = gatekeeper_entry()
    if entry is None:
        raise errors.KitError("the gatekeeper user (%s) does not exist on this machine; run `kit host setup --apply` first, "
                              "or pass --key-path" % hostmod.load().users()["gatekeeper"])
    return os.path.join(entry.pw_dir, ".kit", "gatekeeper-app.pem")


def run_flow(org: str, name: str, key_path: str, port: int, web: str, api: str, open_browser: bool,
             timeout: float, owner: Optional[Tuple[int, int]] = None, force: bool = False, harden_folder: bool = False,
             say=print) -> Dict[str, Any]:
    state = secrets.token_urlsafe(16)
    done: Dict[str, Any] = {}
    finished = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a) -> None:
            return

        def reply(self, code: int, text: str) -> None:
            body = text.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            url = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(url.query)
            if url.path == "/":
                action = "%s/organizations/%s/settings/apps/new?state=%s" % (web.rstrip("/"), urllib.parse.quote(org), state)
                self.reply(200, form_page(action, manifest(org, name, redirect)))
            elif url.path == "/callback":
                if query.get("state", [""])[0] != state or not query.get("code"):
                    self.reply(400, "<p>Wrong or missing state; run <code>kit app create</code> again.</p>")
                    return
                try:
                    app = convert(api, query["code"][0])
                except errors.KitError as exc:
                    done["error"] = str(exc)
                    self.reply(500, "<p>Failed: %s</p>" % html.escape(done["error"]))
                    finished.set()
                    return
                try:
                    if "pem" not in app:
                        raise errors.KitError("GitHub's answer had no private key")
                    write_key(key_path, app["pem"], owner, force, harden_folder)
                    done.update({k: app.get(k) for k in ("id", "slug", "html_url", "client_id")})
                    self.reply(200, "<p>App %s created. Back to the terminal for the next steps.</p>" % html.escape(str(app.get("slug"))))
                except (errors.KitError, OSError) as exc:
                    done["error"] = ("the App %s already exists on GitHub (%s) but its key was not saved to %s: %s. In the App's settings "
                                     "click \"Generate a private key\" and save it there (mode 600), or delete the App and run again"
                                     % (app.get("slug"), app.get("html_url"), key_path, exc))
                    self.reply(500, "<p>Failed: %s</p>" % html.escape(done["error"]))
                finished.set()
            else:
                self.reply(404, "not here")

    try:
        server = http.server.HTTPServer(("127.0.0.1", port), Handler)
    except OSError as exc:
        raise errors.KitError("cannot listen on 127.0.0.1:%d (%s); pick another with --port" % (port, exc.strerror))
    redirect = "http://127.0.0.1:%d/callback" % server.server_address[1]
    start = "http://127.0.0.1:%d/" % server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    say("Open %s in the browser where you are signed in to GitHub as an owner of %s." % (start, org))
    say("It sends the App manifest to GitHub; check the name, then click \"Create GitHub App for %s\"." % org)
    if open_browser:
        webbrowser.open(start)
    try:
        if not finished.wait(timeout):
            raise errors.KitError("no answer from GitHub within %d s; run `kit app create` again" % timeout)
    finally:
        server.shutdown()
        server.server_close()
    if done.get("error"):
        raise errors.KitError(done["error"])
    return done


APP_CREATE_DETAILS = """
Before you start:
  - you are an owner of the org, and signed in to GitHub as that owner in this machine's browser;
  - `kit host setup --apply` has run on this Runner host, so the gatekeeper user exists;
  - run it with sudo, so the key can be written to the gatekeeper user's home (mode 600, owned by that user);
  - no gh login or token is needed: GitHub's manifest flow returns the App's id and key for one click.
What happens: it shows http://127.0.0.1:<port>/ (and opens it, unless run under sudo or with --no-browser; then open it
yourself in the browser on this machine). That page forwards the App's manifest to
github.com/organizations/<org>/settings/apps/new. Check the name and click "Create GitHub App for <org>". GitHub sends
you back to 127.0.0.1; the kit saves the private key and prints the App id and the next steps (install on selected
repos, `kit host set-app`, ruleset bypass, `kit host check`).
Trouble: 404 on GitHub = you are not an owner of the org or the org name is wrong; "port in use" = pass --port;
"Name is already in use" on GitHub = pick another --name. Full guide: docs/setup/github-app.md.
"""


@command("app create", "Create the Gatekeeper GitHub App for an org (manifest flow in your browser) and save its key for the gatekeeper user",
         "kit app create --org my-org",
         [opt("--org", required=True, help="the GitHub organization; you must be one of its owners"),
          opt("--name", default="kit-gatekeeper", help="the App's name (must be unique on GitHub)"),
          opt("--key-path", help="where the private key goes (default: the host config's app-key, else "
                                 "~kit-gatekeeper/.kit/gatekeeper-app.pem); written 0600, never printed"),
          opt("--force", action="store_true", help="replace a key that is already at --key-path"),
          opt("--port", type=int, default=8771, help="local port for the page and GitHub's redirect (127.0.0.1 only)"),
          opt("--no-browser", action="store_true", help="print the local page's address instead of opening a browser"),
          opt("--timeout", type=float, default=900, help="seconds to wait for the click on GitHub"),
          opt("--web", default="https://github.com", help="GitHub web address (GitHub Enterprise or tests)"),
          opt("--api", default="https://api.github.com", help="GitHub API address (GitHub Enterprise or tests)")],
         runnable_example=False, details=APP_CREATE_DETAILS)
def cmd_app_create(args) -> int:
    key_path = args.key_path or default_key_path()
    entry = gatekeeper_entry()
    owner = None
    if os.geteuid() == 0:
        if entry is None:
            raise errors.KitError("the gatekeeper user (%s) does not exist; run `kit host setup --apply` first"
                                  % hostmod.load().users()["gatekeeper"])
        owner = (entry.pw_uid, entry.pw_gid)
    else:
        print("warning: not running as root, so the key will not be handed to the gatekeeper user; chown it yourself, or rerun with sudo",
              file=sys.stderr)
    harden = entry is not None and os.path.dirname(os.path.abspath(key_path)) == os.path.join(entry.pw_dir, ".kit")
    check_writable(key_path, args.force)
    browser = not args.no_browser and os.geteuid() != 0
    app = run_flow(args.org, args.name, key_path, args.port, args.web, args.api, browser, args.timeout, owner, args.force, harden)
    print("")
    print("Created GitHub App %s (app id %s). Its private key is in %s (mode 600)." % (app.get("slug"), app.get("id"), key_path))
    print("Next:")
    print("  1. Install it on the org, on selected repos only: https://github.com/apps/%s/installations/new" % app.get("slug"))
    print("     The installation id is the number at the end of the page address after you save.")
    print("  2. Put both ids in this host's config:")
    print("     sudo python3 kit.pyz host set-app --app-id %s --installation-id <id> --app-slug %s --app-key %s"
          % (app.get("id"), app.get("slug"), key_path))
    print("  3. On each repo with a ruleset on main, add the App to the ruleset's bypass list (Always allow).")
    print("  4. Check: sudo -u kit-gatekeeper -H python3 /usr/local/lib/kit/kit.pyz host check")
    return 0


def set_app_row(text: str, opts: Dict[str, str]) -> str:
    """Replace the `github` row (commented or not) with one holding opts; keep everything else."""
    row = "github   " + "  ".join("%s=%s" % (k, v) for k, v in opts.items())
    lines, placed = [], False
    for line in text.splitlines():
        bare = line.lstrip("# ").split()
        if bare[:1] == ["github"]:
            if not placed:
                lines.append(row)
                placed = True
            continue
        lines.append(line)
    if not placed:
        lines.append(row)
    return "\n".join(lines) + "\n"


@command("host set-app", "Write the Gatekeeper App's ids and key path into this host's config (the `github` row)",
         "kit host set-app --app-id 123456 --installation-id 7890123",
         [opt("--app-id", required=True), opt("--installation-id", required=True),
          opt("--app-key", help="the App's private key (default: the current row's app-key, else the gatekeeper user's)"),
          opt("--app-slug", default="kit-gatekeeper")], runnable_example=False)
def cmd_host_set_app(args) -> int:
    path = hostmod.config_path()
    if not os.path.isfile(path):
        raise errors.KitError("no host config at %s. Make it with: sudo python3 kit.pyz host setup --repo <org>/<name> --apply" % path)
    for value in (args.app_id, args.installation_id):
        if not value.isdigit():
            raise errors.KitError("ids are numbers; got %r" % value)
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    key = args.app_key or hostmod.load().github().get("app-key") or default_key_path()
    new = set_app_row(text, {"app-id": args.app_id, "installation-id": args.installation_id, "app-key": key, "app-slug": args.app_slug})
    if new != text:
        with open(path + ".new", "w", encoding="utf-8") as handle:
            handle.write(new)
        shutil.copymode(path, path + ".new")
        os.replace(path + ".new", path)
    print("%s: github app-id=%s installation-id=%s app-key=%s" % (path, args.app_id, args.installation_id, key))
    if not os.path.isfile(key):
        print("warning: %s does not exist yet; run `kit app create` or move the .pem there (mode 600)" % key)
    return 0
