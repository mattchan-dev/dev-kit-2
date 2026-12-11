"""kit.lock: which kit judges this project (version and checksum of kit.pyz) and the Gatekeeper's public key."""
import hashlib
from typing import Dict, Optional

FIELDS = ("version", "checksum", "public-key", "source")


def parse(text: Optional[str]) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for line in (text or "").splitlines():
        key, sep, value = line.partition("=")
        if sep and not line.lstrip().startswith("#"):
            values[key.strip()] = value.strip()
    return values


def render(values: Dict[str, str]) -> str:
    lines = ["# Owner-only. Which kit judges this project, and the signing key of every Runner host (host-key.<name>).",
             "# Changed only in a PR the Owner approves (`kit upgrade`, or adding a host's key)."]
    for key in FIELDS:
        if values.get(key):
            lines.append("%s=%s" % (key, values[key]))
    for key in sorted(values):
        if key.startswith("host-key.") and values[key]:
            lines.append("%s=%s" % (key, values[key]))
    return "\n".join(lines) + "\n"


def host_keys(values: Dict[str, str]) -> Dict[str, str]:
    """Runner host name -> public key. A lone `public-key=` counts as the key of a host named `default`."""
    keys = {k[len("host-key."):]: v for k, v in values.items() if k.startswith("host-key.") and v}
    if values.get("public-key"):
        keys.setdefault("default", values["public-key"])
    return keys


def checksum(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()
