"""install.sh, published beside kit.pyz on each release: one line puts the kit on a new machine and starts `kit setup`.

    curl -fsSL https://github.com/<kit-org>/dev-kit-2/releases/latest/download/install.sh | sh -s -- --role host --repo <org>/<repo>

The script carries its release's version and kit.pyz sha256, so it installs exactly that kit and refuses anything else.
It checks for python3, git, curl and ssh-keygen and says how to get each one; installs kit.pyz at the launcher path only
when there is no launcher yet (an existing launcher is updated with `sudo kit host update-launcher`, which follows the
repos' pin); adds a small `kit` command; then runs `kit setup`. Arguments after `sh -s --` go to `kit setup`.
"""
import re

from kit import errors

TEMPLATE = r"""#!/bin/sh
set -eu
KIT_VERSION='@VERSION@'
KIT_SHA256='@SHA256@'
KIT_URL='@URL@'
LAUNCHER="${KIT_LAUNCHER:-/usr/local/lib/kit/kit.pyz}"
BIN="${KIT_BIN:-/usr/local/bin}"
say() { printf '%s\n' "$*"; }
need() {
  command -v "$1" >/dev/null 2>&1 && return 0
  say "kit install: $1 is missing. $2" >&2
  exit 1
}
as_root() { if [ "$(id -u)" = 0 ]; then "$@"; else sudo "$@"; fi; }
case "$(uname -s)" in
  Darwin) hint_py='xcode-select --install (or: brew install python git)'; hint_ssh='it comes with macOS' ;;
  *) hint_py='sudo apt install -y python3 git curl openssh-client (or your distro'"'"'s package manager)'; hint_ssh="$hint_py" ;;
esac
need python3 "Install it: $hint_py"
need git "Install it: $hint_py"
need curl "Install it: $hint_py"
need ssh-keygen "Install it: $hint_ssh"
[ "$(id -u)" = 0 ] || need sudo "Run this as root, or install sudo"
python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' || { say "kit install: python3 is older than 3.8; install a newer one" >&2; exit 1; }
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
check() { python3 -c 'import hashlib,sys; sys.exit(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest() != sys.argv[2])' "$1" "$KIT_SHA256"; }
old_launcher=''
if [ -f "$LAUNCHER" ]; then
  say "A kit launcher is already installed at $LAUNCHER; it is updated with: sudo kit host update-launcher"
  python3 "$LAUNCHER" setup --help >/dev/null 2>&1 || old_launcher=1
else
  say "Downloading kit $KIT_VERSION ..."
  curl -fsSL -o "$d/kit.pyz" "$KIT_URL"
  check "$d/kit.pyz" || { say "kit install: the download does not match its checksum; nothing installed" >&2; exit 1; }
  as_root install -d -m 755 "$(dirname "$LAUNCHER")"
  as_root install -m 755 "$d/kit.pyz" "$LAUNCHER.new"
  check "$LAUNCHER.new" || { as_root rm -f "$LAUNCHER.new"; say "kit install: the installed copy does not match; nothing installed" >&2; exit 1; }
  as_root mv -f "$LAUNCHER.new" "$LAUNCHER"
  say "Installed kit $KIT_VERSION at $LAUNCHER"
fi
if [ ! -e "$BIN/kit" ] || grep -qF "$LAUNCHER" "$BIN/kit" 2>/dev/null; then
  printf '#!/bin/sh\nexec python3 "%s" "$@"\n' "$LAUNCHER" > "$d/kit"
  as_root install -d -m 755 "$BIN"
  as_root install -m 755 "$d/kit" "$BIN/kit"
else
  say "$BIN/kit is something else; left alone. Run the kit as: python3 $LAUNCHER"
fi
if [ -n "$old_launcher" ]; then
  say "That launcher is older than kit setup. Update it first: sudo python3 $LAUNCHER host check prints the update line"
  say "(sudo kit host update-launcher on a launcher that has it), then run: kit setup"
  exit 0
fi
if [ -z "${KIT_NO_SETUP:-}" ] && [ -r /dev/tty ] && [ -t 1 ]; then
  say ""
  rm -rf "$d"
  exec python3 "$LAUNCHER" setup "$@" < /dev/tty
fi
say "Next: kit setup"
"""


def script(version: str, checksum: str, repo: str) -> str:
    """install.sh for one release of repo (<org>/<name>); checksum is kit.lock's form, sha256:<hex>."""
    sha = checksum.split(":", 1)[-1]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", version) or not re.fullmatch(r"[0-9a-f]{64}", sha) \
            or not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", repo):
        raise errors.KitError("install.sh needs a plain version, a sha256 and <org>/<repo>")
    url = "https://github.com/%s/releases/download/%s/kit.pyz" % (repo, version)
    return TEMPLATE.replace("@VERSION@", version).replace("@SHA256@", sha).replace("@URL@", url)
