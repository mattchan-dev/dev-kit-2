"""The signing service. It lives inside the Gatekeeper's supervisor process, under the gatekeeper OS user.

There is no socket, port or shared file: the runner user has nothing to talk to. The key file sits in a folder only the
gatekeeper user can read (0700). Signatures are OpenSSH signatures (`ssh-keygen -Y`, ed25519), which macOS and Linux
both ship, so the kit needs no crypto library. Anyone can verify with the public key committed in kit.lock.
"""
import os
import stat
import subprocess
import tempfile

from kit import errors

NAMESPACE = "kit-pass-certificate"
IDENTITY = "gatekeeper"


def make_key(path: str) -> str:
    """Make a new ed25519 key pair (0600 private key in a 0700 folder). Returns the public key line."""
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    if os.path.exists(path):
        raise errors.KitError("a signing key already exists at %s; refusing to replace it" % path)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "kit-gatekeeper", "-f", path], check=True,
                   capture_output=True)
    os.chmod(path, 0o600)
    return public_key(path)


def public_key(path: str) -> str:
    with open(path + ".pub", encoding="utf-8") as handle:
        parts = handle.read().split()
    return "%s %s" % (parts[0], parts[1])


def check_key_private(path: str) -> None:
    st = os.stat(path)
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise errors.KitError("the signing key %s is readable by other users; chmod 600 it (and 700 its folder)" % path)
    folder = os.stat(os.path.dirname(path))
    if folder.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise errors.KitError("the signing key folder %s is open to other users; chmod 700 it" % os.path.dirname(path))


def sign(key_path: str, payload: bytes) -> str:
    check_key_private(key_path)
    with tempfile.TemporaryDirectory() as folder:
        data = os.path.join(folder, "certificate")
        with open(data, "wb") as handle:
            handle.write(payload)
        proc = subprocess.run(["ssh-keygen", "-Y", "sign", "-q", "-f", key_path, "-n", NAMESPACE, data], capture_output=True, text=True)
        if proc.returncode != 0:
            raise errors.KitError("signing failed: %s" % proc.stderr.strip()[:300])
        with open(data + ".sig", encoding="utf-8") as handle:
            return handle.read()


def verify(public_key_line: str, payload: bytes, signature: str) -> bool:
    if not public_key_line or not signature:
        return False
    with tempfile.TemporaryDirectory() as folder:
        signers = os.path.join(folder, "allowed_signers")
        with open(signers, "w", encoding="utf-8") as handle:
            handle.write('%s namespaces="%s" %s\n' % (IDENTITY, NAMESPACE, public_key_line))
        sig = os.path.join(folder, "certificate.sig")
        with open(sig, "w", encoding="utf-8") as handle:
            handle.write(signature)
        proc = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", signers, "-I", IDENTITY, "-n", NAMESPACE, "-s", sig],
                              input=payload, capture_output=True)
        return proc.returncode == 0
