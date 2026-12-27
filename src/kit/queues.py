"""Machine-wide queues: express (15 slots, 10 s cap), standard and heavy, sized per host (see slots()).

Reused from the old kit's lane tools (lane.py, lane_shared.py). A slot is an fcntl.flock on an open file, so the
kernel frees it when the holder exits, crashes or is killed; there are no pid files. Every OS user on the Runner host
shares one queue folder (`kit host setup` makes it sticky, mode 1777), so everyone waits in one line.

Nesting: a command that already holds a queue (KIT_QUEUE_RANK) can start another without deadlock: holding heavy
covers standard and express. Express waiters go first come, first served.

Overrun: an express job past its cap is stopped. If its check is rerun-safe it goes to the back of the standard
queue; otherwise it fails with "move to the standard queue". Overruns are counted per check; repeat offenders are flagged.
"""
import contextlib
import fcntl
import json
import os
import re
import select
import signal
import stat
import subprocess
import sys
import threading
import time
from typing import Dict, Iterator, List, Optional

from kit import host as hostmod, osusers, secretguard

QUEUES = ("express", "standard", "heavy")
RANKS = {"express": 1, "standard": 1, "heavy": 2}
EXPRESS_SLOTS = 15
DEFAULT_EXPRESS_CAP_S = 10
OVERRUN_FLAG_AT = 3
LOG_KEEP = 50
POLL_S = 0.1
WAIT_NOTICE_S = 5
TEXT_CAPS = {"command": 300, "cwd": 300, "branch": 200, "by": 200, "log": 120, "slot": 20, "queue": 10, "state": 10, "check": 80}
META_MAX_BYTES = 8192
OVERRUN_EXIT = 124


def shared_default() -> str:
    return "/Users/Shared/kit-queues" if sys.platform == "darwin" else "/var/lib/kit/queues"


def queue_dir() -> str:
    """KIT_QUEUE_DIR, else the host's shared folder when `kit host setup` made it, else a per-user temp folder."""
    path = os.environ.get("KIT_QUEUE_DIR")
    if path:
        os.makedirs(path, exist_ok=True)
        return path
    shared = shared_default()
    try:
        st = os.lstat(shared)
        if stat.S_ISDIR(st.st_mode) and st.st_mode & stat.S_ISVTX and st.st_uid in (0, os.getuid()):
            return shared
    except OSError:
        pass
    path = os.path.join(os.environ.get("TMPDIR", "/tmp"), "kit-queues-%d" % os.getuid())
    os.makedirs(path, exist_ok=True)
    return path


def log_dir() -> str:
    return os.environ.get("KIT_QUEUE_LOG_DIR") or os.path.join(os.path.expanduser("~"), ".kit", "queue-logs")


def cpu_slots(queue: str, cores: int) -> int:
    """Slots a host with this many cores gets: heavy one per 6 cores (1 to 3), standard one per 4 cores (at least 3)."""
    if queue == "heavy":
        return min(3, max(1, cores // 6))
    if queue == "standard":
        return max(3, cores // 4)
    return EXPRESS_SLOTS


def _count(raw: str) -> Optional[int]:
    try:
        return max(1, int(raw)) if raw else None
    except ValueError:
        return None


def host_slots(queue: str, host: hostmod.Host) -> Optional[int]:
    """The host config's `queue <name> slots=N` row, if any."""
    for row in host.rows:
        if row.kind == "queue" and row.name == queue:
            return _count(row.opts.get("slots", ""))
    return None


def readable_host() -> hostmod.Host:
    """The host config, or an empty one when this user may not read it (a missing file already loads as empty)."""
    try:
        return hostmod.load()
    except OSError:
        return hostmod.Host([])


def slots(queue: str, host: Optional[hostmod.Host] = None) -> int:
    """KIT_QUEUE_<NAME>_SLOTS, else the host config's queue row, else what the host's cores allow."""
    found = _count(os.environ.get("KIT_QUEUE_%s_SLOTS" % queue.upper(), ""))
    if found is None and queue != "express":
        found = host_slots(queue, host or readable_host())
    return found if found is not None else cpu_slots(queue, os.cpu_count() or 1)


def lock_name(queue: str, index: int) -> str:
    """Heavy slot 0 keeps the file name older kits lock, so an older kit's heavy job and this kit's never overlap."""
    return "heavy" if queue == "heavy" and index == 0 else "%s-%d" % (queue, index)


def cpus_per_heavy_slot(host: Optional[hostmod.Host] = None) -> int:
    return max(1, (os.cpu_count() or 1) // slots("heavy", host))


def express_cap_s() -> float:
    try:
        return float(os.environ.get("KIT_QUEUE_EXPRESS_CAP_S", DEFAULT_EXPRESS_CAP_S))
    except ValueError:
        return DEFAULT_EXPRESS_CAP_S


def _own_dir(path: str, uid: int) -> bool:
    try:
        os.mkdir(path, 0o755)
    except FileExistsError:
        pass
    except OSError:
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == uid


def my_meta_dir(root: str) -> Optional[str]:
    uid = os.getuid()
    user_dir = os.path.join(root, "u-%d" % uid)
    meta = os.path.join(user_dir, "meta")
    if _own_dir(user_dir, uid) and _own_dir(meta, uid):
        return meta
    return None


def open_lock(root: str, name: str):
    """Lock file opened read-only, never following a link (another user can write the folder)."""
    path = os.path.join(root, name)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | nofollow, 0o644))
    except FileExistsError:
        pass
    flags = os.O_RDONLY | nofollow | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    handle = open(path, "r", opener=lambda p, _f: os.open(p, flags))
    if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
        handle.close()
        raise OSError("queue lock %s is not a regular file" % path)
    return handle


def _try_lock(handle) -> bool:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def clean_meta(record) -> Optional[dict]:
    if not isinstance(record, dict):
        return None
    pid = record.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    cleaned = {"pid": pid}
    for key, cap in TEXT_CAPS.items():
        value = record.get(key)
        if value is not None and not isinstance(value, str):
            return None
        cleaned[key] = value[:cap] if value else value
    for key in ("queued_at", "started_at"):
        value = record.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
            return None
        cleaned[key] = value
    return cleaned


def read_meta(path: str, uid: int) -> Optional[dict]:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != uid or st.st_size > META_MAX_BYTES:
            return None
        record = json.loads(os.read(fd, META_MAX_BYTES).decode("utf-8", "replace"))
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)
    return clean_meta(record)


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


PID_REUSE_SLACK_SECONDS = 5


def process_age_seconds(pid: int) -> Optional[float]:
    """How long the process with this pid has run, from `ps -o etime=` ([[dd-]hh:]mm:ss); None when ps cannot tell."""
    try:
        text = subprocess.run(["ps", "-o", "etime=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.fullmatch(r"(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+)", text)
    if not match:
        return None
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return float(((days * 24 + hours) * 60 + minutes) * 60 + seconds)


def pid_reused(record: dict, now: float) -> bool:
    """A record's pid now names a process that started after the record was written: the run died and the pid came back."""
    written = record.get("queued_at") or record.get("started_at")
    age = process_age_seconds(record["pid"])
    return written is not None and age is not None and now - age > written + PID_REUSE_SLACK_SECONDS


def all_meta(root: str) -> List[dict]:
    """Every live run's status record, from every user's u-<uid>/meta folder whose owner matches its name."""
    records = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return records
    for name in names:
        match = re.fullmatch(r"u-(\d+)", name)
        if not match:
            continue
        uid = int(match.group(1))
        meta = os.path.join(root, name, "meta")
        try:
            if os.lstat(os.path.join(root, name)).st_uid != uid or os.lstat(meta).st_uid != uid:
                continue
            files = sorted(f for f in os.listdir(meta) if f.endswith(".json") and not f.startswith("."))
        except OSError:
            continue
        for file_name in files:
            record = read_meta(os.path.join(meta, file_name), uid)
            if record and pid_alive(record["pid"]) and not pid_reused(record, time.time()):
                record["user"] = osusers.name_of(uid)
                records.append(record)
    return records


def started_by(env: Dict[str, str]) -> str:
    if env.get("KIT_QUEUE_OWNER"):
        return env["KIT_QUEUE_OWNER"]
    if env.get("GITHUB_ACTIONS") == "true":
        return "GitHub Actions %s %s" % (env.get("GITHUB_REPOSITORY", "").split("/")[-1], env.get("GITHUB_REF_NAME", ""))
    if env.get("KIT_ROLE"):
        return env["KIT_ROLE"]
    if env.get("CLAUDECODE"):
        return "Claude session " + env.get("CLAUDE_CODE_SESSION_ID", "")[:8]
    return "terminal"


def safe_cwd() -> str:
    """The current folder, or "" when this user may not read it (`sudo -u kit-gatekeeper` from inside /Users/<owner>)."""
    try:
        return os.getcwd()
    except OSError:
        return ""


class Ticket:
    """One run's place in a queue, and its status file for the dashboard."""

    def __init__(self, queue: str, command: str, check: str = ""):
        self.root = queue_dir()
        self.queue = queue
        self.meta = {"pid": os.getpid(), "queue": queue, "command": secretguard.scrub(command)[:300], "check": check or None,
                     "cwd": safe_cwd(), "by": started_by(dict(os.environ)), "queued_at": time.time(), "started_at": None,
                     "state": "waiting", "slot": None, "log": None}
        self.meta_path = None
        meta_dir = my_meta_dir(self.root)
        if meta_dir:
            self.meta_path = os.path.join(meta_dir, "%d-%d.json" % (os.getpid(), id(self)))
        self.handle = None

    def write(self, **fields) -> None:
        self.meta.update(fields)
        if not self.meta_path:
            return
        tmp = self.meta_path + ".tmp"
        try:
            with open(tmp, "w") as handle:
                json.dump(self.meta, handle)
            os.replace(tmp, self.meta_path)
        except OSError:
            pass

    def clear(self) -> None:
        if self.meta_path:
            with contextlib.suppress(OSError):
                os.unlink(self.meta_path)

    def older_express_waiter(self) -> bool:
        mine = (self.meta["queued_at"], self.meta["pid"], self.meta_path or "")
        for record in all_meta(self.root):
            if record.get("queue") != "express" or record.get("state") != "waiting":
                continue
            if (record["queued_at"] or 0, record["pid"]) < mine[:2] and record["pid"] != self.meta["pid"]:
                return True
        return False

    def acquire(self) -> None:
        count = slots(self.queue)
        names = [lock_name(self.queue, i) for i in range(count)]
        handles = [open_lock(self.root, name) for name in names]
        self.write(state="waiting")
        last_notice = time.time()
        while True:
            fair = self.queue != "express" or not self.older_express_waiter()
            got = next((h for h in handles if fair and _try_lock(h)), None)
            if got is not None:
                break
            if time.time() - last_notice > WAIT_NOTICE_S:
                print("waiting for the %s queue" % self.queue, file=sys.stderr, flush=True)
                last_notice = time.time()
            time.sleep(POLL_S)
        for handle in handles:
            if handle is not got:
                handle.close()
        self.handle = got
        self.write(state="running", slot=os.path.basename(got.name), started_at=time.time())

    def release(self) -> None:
        if self.handle:
            self.handle.close()
            self.handle = None
        self.clear()


def held_rank() -> int:
    try:
        return int(os.environ.get("KIT_QUEUE_RANK", "0"))
    except ValueError:
        return 0


@contextlib.contextmanager
def slot(queue: str, command: str = "", check: str = "") -> Iterator[None]:
    """Hold a slot in `queue` for the body. Free when this process already holds an equal or higher rank."""
    if queue not in QUEUES:
        raise ValueError("unknown queue %r; use express, standard or heavy" % queue)
    if held_rank() >= RANKS[queue]:
        yield
        return
    ticket = Ticket(queue, command, check)
    previous = os.environ.get("KIT_QUEUE_RANK")
    try:
        ticket.acquire()
        os.environ["KIT_QUEUE_RANK"] = str(RANKS[queue])
        yield
    finally:
        ticket.release()
        if previous is None:
            os.environ.pop("KIT_QUEUE_RANK", None)
        else:
            os.environ["KIT_QUEUE_RANK"] = previous


def _stop_group(proc: subprocess.Popen) -> None:
    with contextlib.suppress(OSError):
        os.killpg(proc.pid, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(2)
    with contextlib.suppress(OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(5)


def _open_log(name: str):
    folder = log_dir()
    try:
        os.makedirs(folder, exist_ok=True)
        slug = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:40] or "run"
        path = os.path.join(folder, "queue-%s-%d-%s.log" % (time.strftime("%Y%m%d-%H%M%S"), os.getpid(), slug))
        logs = sorted((e for e in os.scandir(folder) if e.name.startswith("queue-")), key=lambda e: e.stat().st_mtime, reverse=True)
        for entry in logs[LOG_KEEP - 1:]:
            with contextlib.suppress(OSError):
                os.unlink(entry.path)
        return path, open(path, "ab", buffering=0)
    except OSError:
        return None, None


class RunResult:
    def __init__(self, code: int, output: str, queue: str, moved: bool = False, overran: bool = False):
        self.code = code
        self.output = output
        self.queue = queue
        self.moved = moved
        self.overran = overran


@contextlib.contextmanager
def defer_launch_alarm() -> Iterator[None]:
    """Deliver a deadline after Popen gives cleanup the child's process group."""
    handler = signal.getsignal(signal.SIGALRM)
    if not callable(handler) or threading.current_thread() is not threading.main_thread():
        yield
        return
    pending = []
    try:
        signal.signal(signal.SIGALRM, lambda signum, frame: pending.append(signum))
        yield
    finally:
        signal.signal(signal.SIGALRM, handler)
        if pending:
            signal.raise_signal(signal.SIGALRM)


def _run_capped(cmd: List[str], cap: Optional[float], cwd: Optional[str], env: Optional[Dict[str, str]], log) -> tuple:
    chunks: List[bytes] = []
    stop = threading.Event()

    def pump() -> None:
        with proc.stdout as output:
            ready = select.poll()
            ready.register(output, select.POLLIN)
            while not stop.is_set():
                if not ready.poll(100):
                    continue
                chunk = os.read(output.fileno(), 65536)
                if not chunk:
                    return
                chunks.append(chunk)
                if log is not None:
                    with contextlib.suppress(OSError):
                        log.write(chunk)

    reader = threading.Thread(target=pump, daemon=True)
    overran = False
    proc = None
    try:
        with defer_launch_alarm():
            proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        reader.start()
        try:
            code = proc.wait(cap)
        except subprocess.TimeoutExpired:
            overran = True
            _stop_group(proc)
            code = OVERRUN_EXIT
        reader.join(5)
        if reader.is_alive():
            _stop_group(proc)
            code = code or 1
            chunks.append(b"\nCommand exited but output stayed open for five seconds. Check for background processes.\n")
        stop.set()
        reader.join(0.5)
    except BaseException:
        stop.set()
        if proc is not None:
            _stop_group(proc)
            if reader.ident is None:
                proc.stdout.close()
        raise
    return code, b"".join(chunks).decode("utf-8", "replace"), overran


def record_overrun(check: str) -> int:
    path = os.path.join(queue_dir(), "u-%d" % os.getuid(), "overruns.json")
    counts: Dict[str, int] = {}
    with contextlib.suppress(OSError, ValueError):
        with open(path) as handle:
            counts = json.load(handle)
    counts[check] = int(counts.get(check, 0)) + 1
    with contextlib.suppress(OSError):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            json.dump(counts, handle)
    return counts[check]


def run(queue: str, cmd: List[str], check: str = "", rerun_safe: bool = False, cwd: Optional[str] = None,
        env: Optional[Dict[str, str]] = None) -> RunResult:
    """Run cmd in a slot of `queue`, capture its output (also kept in a queue log for the dashboard)."""
    label = check or os.path.basename(cmd[0])
    cap = express_cap_s() if queue == "express" else None
    log_path, log = _open_log(label)
    run_env = dict(env if env is not None else os.environ)
    try:
        with slot(queue, " ".join(cmd), check):
            run_env["KIT_QUEUE_RANK"] = os.environ.get("KIT_QUEUE_RANK", "0")
            code, output, overran = _run_capped(cmd, cap, cwd, run_env, log)
        if not overran:
            return RunResult(code, output, queue)
        count = record_overrun(label)
        note = "\n%s went over the express cap of %gs and was stopped" % (label, cap)
        if count >= OVERRUN_FLAG_AT:
            note += " (overrun %d times: flagged; move it to the standard queue in kit-settings)" % count
        if not rerun_safe:
            return RunResult(OVERRUN_EXIT, output + note + ". It is not marked rerun-safe, so it failed: move to the standard queue.\n",
                             queue, overran=True)
        with slot("standard", " ".join(cmd), check):
            run_env["KIT_QUEUE_RANK"] = os.environ.get("KIT_QUEUE_RANK", "0")
            code, second, _ = _run_capped(cmd, None, cwd, run_env, log)
        return RunResult(code, output + note + "; it is rerun-safe, so it ran again in the standard queue.\n" + second,
                         "standard", moved=True, overran=True)
    finally:
        if log is not None:
            log.close()
