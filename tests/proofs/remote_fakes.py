"""Fake ssh, sudo, tailscale and browser for `kit dashboard --remote` tests and its proof: no network, no real users.

The fake ssh runs the "remote" command on this machine with the environment in FAKE_REMOTE_ENV (its own PATH with a
fake `kit`, `sudo` and `tailscale`), turns `ssh -t` output into terminal output (CRLF, stderr merged), and serves
`ssh -f -N -L local:127.0.0.1:remote` with a small forwarder process whose pid goes to FAKE_PIDS.
"""
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Dict

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(os.path.dirname(HERE)), "src")
TAILNET_NAME = "thinkpad.tail1234.ts.net"


def write_script(path: str, body: str) -> None:
    with open(path, "w") as handle:
        handle.write(body)
    os.chmod(path, 0o755)


def make_fakes(work: str, served_url_file: str, serve_port: str = "", kit_on_path: bool = True, prompt_seen_file: str = "") -> Dict[str, str]:
    """Fake bin folders under work; returns the variables to add to the local environment."""
    local_bin, remote_bin = os.path.join(work, "bin-local"), os.path.join(work, "bin-remote")
    remote_home = os.path.join(work, "remote-dashboard")
    for folder in (local_bin, remote_bin, remote_home):
        os.makedirs(folder, exist_ok=True)
    me = '#!/bin/sh\nexec "%s" "%s" %%s "$@"\n' % (sys.executable, os.path.abspath(__file__))
    write_script(os.path.join(local_bin, "ssh"), me % "ssh")
    write_script(os.path.join(local_bin, "sudo"), me % "sudo")
    write_script(os.path.join(remote_bin, "sudo"), me % "sudo")
    write_script(os.path.join(remote_bin, "tailscale"), me % "tailscale")
    write_script(os.path.join(local_bin, "fake-browser"), '#!/bin/sh\necho "$1" >> "%s"\n' % os.path.join(work, "opened.txt"))
    if kit_on_path:
        write_script(os.path.join(remote_bin, "kit"), '#!/bin/sh\nexec "%s" -m kit "$@"\n' % sys.executable)
    write_script(os.path.join(remote_bin, "python3"), '#!/bin/sh\nif [ "$1" = /usr/local/lib/kit/kit.pyz ]; then shift; '
                 'exec "%s" -m kit "$@"; fi\nexec "%s" "$@"\n' % (sys.executable, sys.executable))
    host_config = os.path.join(work, "remote-host")
    with open(host_config, "w") as handle:
        handle.write("users runner=kit-fake-runner gatekeeper=kit-fake-gatekeeper reviewer=kit-fake-reviewer\n")
    no_os_users = os.path.join(work, "fake-os-users.json")
    fd = os.open(no_os_users, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump({"admin": False, "users": {}}, handle)
    log = os.path.join(work, "fake.log")
    traced = os.environ.get("KIT_TRACE_DIR")
    python_path = [SRC] + ([p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p] if traced else [])
    remote_env = {"PATH": remote_bin + os.pathsep + "/usr/bin:/bin", "PYTHONPATH": os.pathsep.join(python_path), "HOME": work,
                  "KIT_DASHBOARD_DIR": remote_home, "KIT_HOST_CONFIG": host_config, "FAKE_SUDO_FILE": served_url_file,
                  "FAKE_LOG": log, "FAKE_TAILSCALE_SERVE": serve_port, "FAKE_SUDO_PROMPT": "1", "KIT_FAKE_OS_USERS": no_os_users,
                  "FAKE_SUDO_SEEN": prompt_seen_file}
    remote_env.update({k: v for k, v in os.environ.items() if k in ("KIT_TRACE_DIR", "KIT_TRACE_TEST")})
    return {"PATH": local_bin + os.pathsep + os.environ.get("PATH", ""), "FAKE_REMOTE_ENV": json.dumps(remote_env),
            "FAKE_LOG": log, "FAKE_PIDS": os.path.join(work, "pids"), "FAKE_SUDO_FILE": served_url_file,
            "BROWSER": os.path.join(local_bin, "fake-browser") + " %s"}


def calls(work: str):
    path = os.path.join(work, "fake.log")
    if not os.path.exists(path):
        return []
    with open(path) as handle:
        return [json.loads(line) for line in handle]


def stop_forwarders(work: str) -> None:
    path = os.path.join(work, "pids")
    if os.path.exists(path):
        with open(path) as handle:
            pids = handle.read().split()
        for pid in pids:
            try:
                os.kill(int(pid), signal.SIGTERM)
            except (OSError, ValueError):
                pass


def log(argv) -> None:
    with open(os.environ["FAKE_LOG"], "a") as handle:
        handle.write(json.dumps(argv) + "\n")


def fake_sudo(args) -> int:
    log(["sudo"] + args)
    if os.environ.get("FAKE_SUDO_PROMPT"):
        sys.stderr.write("[sudo] password for tester: ")
        sys.stderr.flush()
        seen = os.environ.get("FAKE_SUDO_SEEN")
        for _ in range(100 if seen else 0):
            if os.path.exists(seen):
                break
            time.sleep(0.05)
        else:
            if seen:
                sys.stderr.write("\nfake sudo: nobody saw the password prompt\n")
                return 1
        sys.stderr.write("\n")
    if len(args) != 4 or args[0] != "-u" or args[2] != "cat" or not args[3].endswith("/.config/kit-dashboard/url.txt"):
        sys.stderr.write("fake sudo: unexpected command\n")
        return 1
    try:
        sys.stdout.write(open(os.environ["FAKE_SUDO_FILE"]).read())
    except OSError:
        sys.stderr.write("sudo: a password is required\n")
        return 1
    return 0


def fake_tailscale(args) -> int:
    log(["tailscale"] + args)
    if args[:2] == ["status", "--json"]:
        print(json.dumps({"Self": {"DNSName": TAILNET_NAME + ".", "HostName": "thinkpad"}}))
    elif args[:3] == ["serve", "status", "--json"]:
        port = os.environ.get("FAKE_TAILSCALE_SERVE")
        web = {TAILNET_NAME + ":443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:%s" % port}}}} if port else {}
        print(json.dumps({"Web": web} if web else {}))
    else:
        return 1
    return 0


def pipe(source: socket.socket, sink: socket.socket) -> None:
    try:
        while True:
            data = source.recv(65536)
            if not data:
                break
            sink.sendall(data)
    except OSError:
        pass
    finally:
        for sock in (source, sink):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def forward(local: int, remote: int) -> None:
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", local))
    server.listen(16)
    while True:
        client, _ = server.accept()
        upstream = socket.create_connection(("127.0.0.1", remote))
        threading.Thread(target=pipe, args=(client, upstream), daemon=True).start()
        threading.Thread(target=pipe, args=(upstream, client), daemon=True).start()


def fake_ssh(args) -> int:
    log(["ssh"] + args)
    flags, spec, rest = set(), None, list(args)
    while rest and rest[0].startswith("-"):
        flag = rest.pop(0)
        if flag in ("-o", "-p", "-i"):
            rest.pop(0)
        elif flag == "-L":
            spec = rest.pop(0)
        else:
            flags.add(flag)
    command = " ".join(rest[1:])
    if spec:
        local, _, remote = spec.split(":")[0], spec.split(":")[1], spec.split(":")[2]
        proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "forward", local, remote], start_new_session=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with open(os.environ["FAKE_PIDS"], "a") as handle:
            handle.write("%d\n" % proc.pid)
        for _ in range(100):
            with socket.socket() as sock:
                if sock.connect_ex(("127.0.0.1", int(local))) == 0:
                    return 0
            time.sleep(0.05)
        return 255
    env = json.loads(os.environ["FAKE_REMOTE_ENV"])
    if "-t" not in flags:
        return subprocess.call(["/bin/sh", "-c", command], env=env, cwd=env["HOME"])
    proc = subprocess.Popen(["/bin/sh", "-c", command], env=env, cwd=env["HOME"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    while True:
        chunk = os.read(proc.stdout.fileno(), 4096)
        if not chunk:
            break
        sys.stdout.buffer.write(chunk.replace(b"\n", b"\r\n"))
        sys.stdout.buffer.flush()
    return proc.wait()


if __name__ == "__main__":
    tool, argv = sys.argv[1], sys.argv[2:]
    if tool == "forward":
        forward(int(argv[0]), int(argv[1]))
    sys.exit({"ssh": fake_ssh, "sudo": fake_sudo, "tailscale": fake_tailscale}[tool](argv))
