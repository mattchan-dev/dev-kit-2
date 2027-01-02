"""Feature proofs, property tests, model checks and their evidence (release 2).

kit-settings rows:
    feature   "sign in"  proof="sh tests/proofs/sign_in.sh"  [required=yes]  [suite=app]  [needs=macos]
    property  "parser round trip"  run="python3 tests/prop_parse.py"  [runs=200]  [required=yes]
    model     "order lifecycle"  run="python3 tests/models/orders.py"  [covers=app/orders.py,app/billing.py]  [required=yes]
    verify    driver=tests/verify.sh
    option    proof-min-runs  15
    option    proof-max-retries  2%

A proof is a command that shows a feature working the way a user would use it. It runs from the repo root with:
    KIT_EVIDENCE_DIR  a folder for screenshots (.png/.jpg), video (.mp4/.mov), diagrams (.mmd/.svg) and logs (.log/.txt)
    KIT_FEATURE       the feature's name
    KIT_VERIFY        the shared verify driver (absolute path), when a `verify` row names one
    KIT_SEED, KIT_RUNS  for `property` rows: the seed to generate inputs from, and how many cases to try
A `model` row runs a model check (a formal model of a state machine that explores its states and checks invariants);
it runs like a property row, without a seed. Its `covers=` lists the source files the model stands for, so a PR that
changes one of them runs the model too. Exit 0 passes the command. A feature also needs a recorded journey.
A failing proof is retried once and the retry is recorded.

Required or advisory: a proof is required when the Owner marks it `required=yes`, or once it has `proof-min-runs` green
runs on the target with under `proof-max-retries` retries (history from merged full checks, kept in refs/kit/status).
Otherwise its failure is a note, not a red PR. Existing tests wrapped as `check` rows are required from day one.

Which proofs run: a PR's full check runs the features the PR touches and the ones it names. Touched: its row is new
or changed in kit-settings, a file its command names changed (any spelling of the path, or the file of `-m module`), or
a helper changed (a file in that file's folder or below that no proof names; only for a folder at least two deep, such
as tests/proofs, so a proof kept straight in tests/ does not fire on every test change), or, for a model row, a file
its `covers=` names (the code it models). Named: the PR fixes or adds the feature
and says so in its Feature proof mark, `applied: feature "name"` (`kit pr --feature "name"` writes it); an unknown name
fails the check. An applied mark that names nothing, on a PR that touches no row or proof, fails the preflight check.
`kit test-drive` runs the touched features. "Still works" is the tests' job on a PR. A proof's `suite=` only groups it
in `kit report tests`. The nightly and release runs drive every feature and count toward graduation, once per commit.
"""
import base64
import hashlib
import io
import json
import os
import random
import re
import shlex
import shutil
import stat
import struct
import sys
import tempfile
import time
import unicodedata
import wave
import zlib
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from kit import errors, github, gitutil, movie, preflight, secretguard
from kit.settings import Row, Settings, parse_rows

EVIDENCE_DIR = ".kit/evidence"
STATUS_MARKER = "<!-- kit:status -->"
EVIDENCE_MARKER = "<!-- kit:evidence -->"
TESTING_HEADING = "## Testing and evidence"
RUNNER_RESULTS = "<!-- kit:runner-results -->"
AUTHOR_RESULT = "<!-- kit:author-result -->"
PROOF_KINDS = ("feature", "property", "model")
IMAGE = (".png", ".jpg", ".jpeg", ".gif")
VIDEO = (".mp4", ".mov", ".webm")
JOURNEY_HELP = ("Write claim=, action= and observed= lines in journey.txt and save the actual output in "
                "observations.txt or attach a recording in KIT_EVIDENCE_DIR. Existing UI, CLI and API records still work.")
DIAGRAM = (".mmd", ".svg")
TEXT = (".log", ".txt", ".md", ".json", ".mmd")
MAX_FILE = 5 * 1024 * 1024
MAX_TOTAL = 20 * 1024 * 1024
MAX_CAPTURES_PER_FEATURE = 256
MAX_CAPTURES = 512
MAX_EVIDENCE_ENTRIES = 4096
MAX_TREE_LINE_BYTES = 4096 + 128
EXCERPT_LINES = 20


class Proof:
    def __init__(self, row: Row):
        self.row = row
        self.name = row.name
        self.kind = row.kind
        self.command = row.opts.get("proof") if row.kind == "feature" else row.opts.get("run")
        self.owner_required = row.opts.get("required") == "yes"
        self.suite = row.opts.get("suite", "")
        self.needs = row.opts.get("needs", "")
        self.runs = int(row.opts.get("runs", "100"))

    def slug(self) -> str:
        return evidence_folder(self.name)


def evidence_folder(name: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-") or "proof"


def all_proofs(settings: Settings) -> List[Proof]:
    return [Proof(r) for kind in PROOF_KINDS for r in settings.of(kind)]


def _proof_rows(settings_text: Optional[str]) -> Dict[str, Row]:
    rows = parse_rows(settings_text or "") if settings_text else []
    return {r.name: r for r in rows if r.kind in PROOF_KINDS}


def proof_files(command: str) -> List[str]:
    """The repo paths a proof command names: each word that is a relative path inside the repo, normalised, plus the
    module file (or package `__main__.py`) of a `-m` word."""
    try:
        words = shlex.split(command or "")
    except ValueError:
        words = (command or "").split()
    found = []
    for before, word in zip([""] + words, words):
        if before == "-m" and re.match(r"^[A-Za-z_][\w.]*$", word):
            module = word.replace(".", "/")
            found += [module + ".py", module + "/__main__.py"]
            continue
        if "/" not in word and "." not in word or word.startswith("-") or os.path.isabs(word):
            continue
        path = os.path.normpath(word)
        if path != "." and not path.startswith(".."):
            found.append(path)
    return found


def covered_files(row: Row) -> List[str]:
    """The files a model row's covers= names, in one spelling; none for other rows."""
    return [os.path.normpath(path) for path in row.list_opt("covers")] if row.kind == "model" else []


def _command(row: Row) -> str:
    return row.opts.get("proof") if row.kind == "feature" else row.opts.get("run")


def touched_features(base_settings: Optional[str], head_settings: Optional[str], changed: List[str]) -> Dict[str, str]:
    """name -> why, for every feature, property or model a PR touches: its row is new or changed between the two kit-settings
    texts, a file its command names changed, a helper changed (a file in the folder, or a subfolder, of one of those
    files that no proof names, before or after the PR), or, for a model row, a file its covers= names changed."""
    before, after = _proof_rows(base_settings), _proof_rows(head_settings)
    files = {name: proof_files(_command(row)) for name, row in after.items()}
    named = {path for paths in files.values() for path in paths}
    named |= {path for row in before.values() for path in proof_files(_command(row))}
    touched = {}
    for name, row in after.items():
        old = before.get(name)
        own = set(files[name])
        folders = {os.path.dirname(path) for path in own if os.path.dirname(path).count("/") >= 1}
        if old is None:
            touched[name] = "new in this PR"
        elif (old.kind, old.args, old.opts) != (row.kind, row.args, row.opts):
            touched[name] = "its row changed"
        elif own & set(changed):
            touched[name] = "its proof changed"
        elif any(path not in named and any(path.startswith(folder + "/") for folder in folders) for path in changed):
            touched[name] = "a helper next to its proof changed"
        elif set(covered_files(row)) & {os.path.normpath(path) for path in changed}:
            touched[name] = MODELLED_WHY
    return touched


NAMED_WHY = "named in the PR as fixed or added"
MODELLED_WHY = "code it models changed"


def named_in_pr(body: Optional[str], known: List[str]) -> Tuple[Dict[str, str], List[str]]:
    """The features the PR names as fixed or added in its Feature proof mark (`feature "name"`), as touched entries,
    and the names kit-settings does not know."""
    names = preflight.named_features(body or "")
    return ({n: NAMED_WHY for n in names if n in known}, [n for n in names if n not in known])


def scope_lines(touched: Dict[str, str], ran: List[str], kinds: Optional[Dict[str, str]] = None) -> List[str]:
    """What the proofs check says about the features it did not run on this PR. kinds: name -> feature or property."""
    new = sorted(n for n, why in touched.items() if why == "new in this PR" and n not in ran)
    lines = ["%s \"%s\": new in this PR, so not on the target yet; shown in the author's evidence" % ((kinds or {}).get(n, "feature"), n)
             for n in new]
    if not touched:
        lines.append("no feature this PR touches (no new or changed feature row or proof, and none named in its Feature proof mark); "
                     "the nightly and release runs drive every feature")
    return lines


def problems(settings: Settings, root: str) -> List[str]:
    """Settings mistakes the quick check reports: a proof with no command, a missing driver, a feature not in the glossary,
    a covers= on a row that is not a model row, or a covers= file that does not exist."""
    found = []
    glossary_path = os.path.join(root, "docs", "GLOSSARY.md")
    glossary = open(glossary_path, encoding="utf-8").read().lower() if os.path.isfile(glossary_path) else ""
    folders = {}
    for proof in all_proofs(settings):
        if proof.slug() in folders:
            found.append("%s and %s share an evidence folder. Give the proofs distinct names." % (folders[proof.slug()], proof.name))
        folders[proof.slug()] = proof.name
        if not proof.command:
            found.append("%s: `%s %s` needs %s" % (proof.row.where(), proof.kind, proof.name,
                                                    'proof="..."' if proof.kind == "feature" else 'run="..."'))
        for path in proof.row.list_opt("covers"):
            if proof.kind != "model":
                found.append("%s: covers= is only for model rows" % proof.row.where())
                break
            if not os.path.isfile(os.path.join(root, path)):
                found.append("%s: `model %s` covers %s, which does not exist" % (proof.row.where(), proof.name, path))
        if proof.kind == "feature" and proof.name.lower() not in glossary:
            found.append("feature \"%s\" is not in docs/GLOSSARY.md; add it there in the user's words" % proof.name)
    for row in settings.of("verify"):
        driver = row.opts.get("driver", "")
        if not driver or not os.path.isfile(os.path.join(root, driver)):
            found.append("%s: the verify driver %s does not exist" % (row.where(), driver or "(none given)"))
    return found


def limits(settings: Settings) -> Dict[str, float]:
    raw = settings.option("proof-max-retries", "2%").rstrip("%")
    return {"min_runs": int(settings.option("proof-min-runs", "15")), "max_retry": float(raw) / 100.0}


def stats(history: List[Dict[str, Any]], name: str) -> Dict[str, Any]:
    runs = [h for h in history if h.get("feature") == name]
    green = [h for h in runs if h.get("ok")]
    retried = [h for h in runs if h.get("retried")]
    rate = (len(retried) / len(runs)) if runs else 0.0
    return {"runs": len(runs), "green": len(green), "retried": len(retried), "retry_rate": rate}


HISTORY_PER_FEATURE = 200


def cap_history(history: List[Dict[str, Any]], per_feature: int = HISTORY_PER_FEATURE) -> List[Dict[str, Any]]:
    """Keep each feature's newest `per_feature` rows, in order. A cap on the whole list would starve a repo with many
    features of the runs it needs to graduate a proof."""
    seen: Dict[Any, int] = {}
    kept = []
    for row in reversed(history):
        key = row.get("feature")
        seen[key] = seen.get(key, 0) + 1
        if seen[key] <= per_feature:
            kept.append(row)
    kept.reverse()
    return kept


def is_required(proof: Proof, history: List[Dict[str, Any]], settings: Settings) -> bool:
    if proof.owner_required:
        return True
    lim = limits(settings)
    st = stats(history, proof.name)
    return st["green"] >= lim["min_runs"] and st["retry_rate"] < lim["max_retry"]


def is_flaky(proof: Proof, history: List[Dict[str, Any]], settings: Settings, retried_now: bool) -> bool:
    st = stats(history + ([{"feature": proof.name, "retried": retried_now, "ok": True}]), proof.name)
    return st["retried"] > 0 and st["retry_rate"] >= limits(settings)["max_retry"]


def shell_for(proof: Proof, evidence: str, driver: str, seed: Optional[int]) -> str:
    """The shell line that runs one proof from the repo root, with its evidence folder and env."""
    env = ["KIT_EVIDENCE_DIR=%s" % shlex.quote(evidence), "KIT_FEATURE=%s" % shlex.quote(proof.name)]
    if driver:
        env.append('KIT_VERIFY="$PWD"/%s' % shlex.quote(driver))
    if seed is not None:
        env += ["KIT_SEED=%d" % seed, "KIT_RUNS=%d" % proof.runs]
    folder = shlex.quote(evidence)
    return "rm -rf %s && mkdir -p %s && %s sh -c %s" % (folder, folder, " ".join(env), shlex.quote(proof.command))


# runner(shell_line, label) -> (exit code, output)
Runner = Callable[[str, str], Any]


def run_all(settings: Settings, runner: Runner, evidence_root: str, history: List[Dict[str, Any]],
            only: Optional[List[str]] = None, seed: Optional[int] = None, platform: str = sys.platform) -> List[Dict[str, Any]]:
    """Run the proofs. only=None runs every one; a list runs just those it names, so an empty list (a PR that touches no
    feature) runs none."""
    driver = (settings.of("verify")[0].opts.get("driver", "") if settings.of("verify") else "")
    results = []
    for proof in all_proofs(settings):
        if only is not None and proof.name not in only:
            continue
        required = is_required(proof, history, settings)
        item: Dict[str, Any] = {"feature": proof.name, "kind": proof.kind, "required": required, "ok": False,
                                "retried": False, "attempts": 0, "seconds": 0.0, "evidence_dir": proof.slug(), "tail": [],
                                "command": proof.command or ""}
        if not proof.command:
            item["tail"] = ["no command"]
            results.append(item)
            continue
        if proof.needs == "macos" and platform != "darwin":
            item.update(ok=False, skipped="needs macOS; the Runner host (a Mac) runs it")
            results.append(item)
            continue
        this_seed = None
        if proof.kind == "property":
            this_seed = seed if seed is not None else random.SystemRandom().randrange(1, 2 ** 31)
            item["seed"] = this_seed
            item["reproduce"] = "kit test-drive --feature %s --seed %d" % (shlex.quote(proof.name), this_seed)
        started = time.time()
        for attempt in (1, 2):
            evidence = os.path.join(evidence_root, proof.slug())
            code, output = runner(shell_for(proof, evidence, driver, this_seed), "proof " + proof.name)
            item["attempts"] = attempt
            item["tail"] = [l for l in secretguard.scrub(output).splitlines() if l.strip()][-15:]
            if code == 0:
                item["ok"] = True
                item["retried"] = attempt == 2
                if proof.kind == "feature":
                    files = collect(evidence_root, None, [proof.slug()])
                    item["journey"], item["capture"] = journey_snapshot(proof.slug(), files)
                break
        item["seconds"] = round(time.time() - started, 1)
        item["flaky"] = is_flaky(proof, history, settings, item["retried"])
        results.append(item)
    return results


def missing_journey(item: Dict[str, Any]) -> bool:
    record = item.get("journey")
    return item.get("kind") == "feature" and item.get("ok") and not (isinstance(record, str) and record.strip())


def verdict_lines(results: List[Dict[str, Any]]) -> List[str]:
    lines = []
    for item in results:
        if item.get("skipped"):
            state = "not run here (%s)" % item["skipped"]
        elif item["ok"]:
            state = "command passed" if missing_journey(item) else "works"
            if item["retried"]:
                state += " after a retry (flaky)"
        else:
            state = "FAILS"
        lines.append("%s \"%s\": %s%s" % (item["kind"], item["feature"], state, "" if item["required"] else " [advisory]"))
        if missing_journey(item):
            lines.append("  Feature evidence missing. " + JOURNEY_HELP)
        if item.get("seed") is not None and not item["ok"]:
            lines.append("  seed %d; reproduce with `%s`" % (item["seed"], item["reproduce"]))
        if not item["ok"] and not item.get("skipped"):
            lines += ["  " + l for l in item["tail"][-5:]]
        if item.get("flaky"):
            lines.append("  flagged flaky: retries are over the limit; it becomes a backlog item any agent can fix")
    return lines


def failed_required(results: List[Dict[str, Any]], runner_side: bool) -> List[Dict[str, Any]]:
    """Required proofs that failed. On the agent's machine a proof that cannot run here does not count; on the runner it does."""
    return [r for r in results if r["required"] and not r["ok"] and (runner_side or not r.get("skipped"))]


SAFE = IMAGE + VIDEO + DIAGRAM + TEXT


def read_regular(path: str, limit: int) -> Optional[bytes]:
    """The file's bytes, or None when it is not a regular file (a link, a device, a pipe) or is over limit.
    Opened with O_NOFOLLOW and checked on the open descriptor, so a link swapped in after a look cannot be followed."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        with os.fdopen(fd, "rb", closefd=False) as handle:
            return handle.read(limit + 1)[:limit]
    finally:
        os.close(fd)


def readable_text(text: str) -> bool:
    """Require a letter, number, punctuation or symbol. Blank Braille and Hangul fillers also have those categories."""
    if "\x00" in text or "\ufffd" in text:
        return False
    blanks = "\u2800\u115f\u1160\u3164\uffa0"
    return any(unicodedata.category(char)[0] in "LNPS" and char not in blanks for char in text)


def journey_format(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 3:
        return ""
    interface, action = lines[:2]
    if interface in ("UI", "CLI", "API"):
        if interface == "CLI":
            if not re.match(r"^\$ \S", action):
                return ""
            action = action[2:]
        if interface == "API" and not re.match(r"^[A-Z]+ (?:/|https?://)", action):
            return ""
        return interface if readable_text(action) and readable_text("\n".join(lines[2:])) else ""
    for field, line in zip(("claim", "action", "observed"), lines):
        key, _, value = line.partition("=")
        if key != field or not readable_text(value):
            return ""
    return "claim"


def png_payload(data: bytes) -> bool:
    """Check chunk boundaries and checksums without expanding the image."""
    if len(data) < 33 or not data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
        return False
    if not all(struct.unpack(">II", data[16:24])):
        return False
    offset, compressed = 8, 0
    while offset + 12 <= len(data):
        size = int.from_bytes(data[offset:offset + 4], "big")
        kind = data[offset + 4:offset + 8]
        end = offset + 8 + size
        if end + 4 > len(data) or zlib.crc32(data[offset + 4:end]) != int.from_bytes(data[end:end + 4], "big"):
            return False
        offset = end + 4
        if kind == b"IDAT":
            compressed += size
        if kind == b"IEND":
            return size == 0 and compressed > 6 and offset == len(data)
    return False


def gif_payload(data: bytes) -> bool:
    """Walk complete images and extensions. A comma in metadata is not an image descriptor."""
    if len(data) < 14 or not data.startswith((b"GIF87a", b"GIF89a")):
        return False

    def palette_size(flags):
        return 3 << ((flags & 7) + 1) if flags & 128 else 0

    width, height, flags = struct.unpack_from("<HHB", data, 6)
    offset = 13 + palette_size(flags)
    found = False
    while offset < len(data):
        marker = data[offset]
        offset += 1
        if marker == 0x3B:
            return found and offset == len(data)
        if marker == 0x21:
            offset += 1
        elif marker == 0x2C and offset + 9 <= len(data):
            x, y, w, h, local = struct.unpack_from("<HHHHB", data, offset)
            if not w or not h or x + w > width or y + h > height or not (flags | local) & 128:
                return False
            offset += 9 + palette_size(local)
            if offset + 2 > len(data) or not 2 <= data[offset] <= 8 or data[offset + 1] == 0:
                return False
            offset += 1
            found = True
        else:
            return False
        while offset < len(data) and data[offset]:
            offset += 1 + data[offset]
        offset += 1
    return False


def jpeg_payload(data: bytes) -> bool:
    """Walk JPEG segments and scans without decoding pixels or treating metadata as image data."""
    if not data.startswith(b"\xff\xd8"):
        return False
    offset = 2
    components: Set[int] = set()
    scanned: Set[int] = set()
    while offset < len(data):
        if data[offset] != 0xff:
            return False
        while offset < len(data) and data[offset] == 0xff:
            offset += 1
        if offset == len(data):
            return False
        marker = data[offset]
        offset += 1
        if marker == 0xd9:
            return offset == len(data) and bool(components) and scanned == components
        if marker < 0xc0 or 0xd0 <= marker <= 0xd8:
            return False
        size = int.from_bytes(data[offset:offset + 2], "big")
        if size < 2 or offset + size > len(data):
            return False
        header = data[offset + 2:offset + size]
        offset += size
        if 0xc0 <= marker <= 0xcf and marker not in (0xc4, 0xc8, 0xcc):
            if components or len(header) < 6 or len(header) != 6 + 3 * header[5]:
                return False
            components = set(header[6::3])
            if not all(struct.unpack(">BHHB", header[:6])) or len(components) != header[5]:
                return False
        if marker != 0xda:
            continue
        if not header or not 1 <= header[0] <= 4 or len(header) != 4 + 2 * header[0]:
            return False
        channels = set(header[1:-3:2])
        if len(channels) != header[0] or not channels <= components:
            return False
        scanned.update(channels)
        interval = offset
        while True:
            end = data.find(b"\xff", offset)
            if end < 0 or end + 1 >= len(data):
                return False
            following = data[end + 1]
            if following == 0:
                offset = end + 2
                continue
            if end == interval:
                return False
            if not 0xd0 <= following <= 0xd7:
                offset = end
                break
            interval = offset = end + 2
    return False


def webm_integer(data: memoryview, offset: int, identifier: bool = False) -> Tuple[int, int]:
    """A variable-length integer retains its width bit only in element IDs."""
    if offset >= len(data):
        raise ValueError("missing WebM integer")
    width = 9 - data[offset].bit_length()
    if width > (4 if identifier else 8) or offset + width > len(data):
        raise ValueError("invalid WebM integer width")
    raw = int.from_bytes(data[offset:offset + width], "big")
    return (raw if identifier else raw & ((1 << (7 * width)) - 1)), width


WEBM_SEGMENT = 0x18538067
WEBM_CLUSTER = 0x1f43b675


def webm_elements(data: memoryview, streaming: int = 0) -> Iterable[Tuple[int, Optional[memoryview]]]:
    """Bound each child to its parent. Open clusters continue inline until the next segment child."""
    offset = 0
    while offset < len(data):
        kind, width = webm_integer(data, offset, identifier=True)
        offset += width
        size, width = webm_integer(data, offset)
        offset += width
        if size == (1 << (7 * width)) - 1:
            if kind != streaming:
                raise ValueError("unexpected open WebM element")
            if kind == WEBM_CLUSTER:
                yield kind, None
                continue
            size = len(data) - offset
        if size > len(data) - offset:
            raise ValueError("truncated WebM element")
        yield kind, data[offset:offset + size]
        offset += size


def webm_video_tracks(tracks: memoryview) -> Set[int]:
    numbers = set()
    for kind, entry in webm_elements(tracks):
        if kind != 0xae:
            continue
        fields = {tag: body for tag, body in webm_elements(entry) if tag in (0xd7, 0x83, 0x86)}
        number = fields.get(0xd7, b"")
        track_type = fields.get(0x83, b"")
        if (1 <= len(number) <= 8 and len(track_type) <= 8 and int.from_bytes(track_type, "big") == 1
                and fields.get(0x86, b"")[:2] == b"V_"):
            numbers.add(int.from_bytes(number, "big"))
    numbers.discard(0)
    return numbers


def webm_video_block(kind: int, body: memoryview, tracks: Set[int]) -> bool:
    """A SimpleBlock or BlockGroup must contain more than the track, timecode and flags."""
    if kind == 0xa0:
        blocks = (value for tag, value in webm_elements(body) if tag == 0xa1)
    elif kind == 0xa3:
        blocks = (body,)
    else:
        return False
    video = False
    for block in blocks:
        track, width = webm_integer(block, 0)
        if len(block) <= width + 3:
            raise ValueError("empty WebM block")
        lacing = block[width + 2] & 0x06
        if track in tracks and not lacing:
            video = True
    return video


def webm_payload(data: bytes) -> bool:
    """Require a complete block from a declared video track, even for streaming recordings."""
    try:
        root = iter(webm_elements(memoryview(data), WEBM_SEGMENT))
        kind, header = next(root)
        if kind != 0x1a45dfa3:
            return False
        document_type = b""
        for tag, value in webm_elements(header):
            if tag == 0x4282:
                document_type = value
        if document_type != b"webm":
            return False
        kind, segment = next(root)
        if kind != WEBM_SEGMENT or next(root, None) is not None:
            return False
        tracks: Set[int] = set()
        video = streaming = False
        for kind, body in webm_elements(segment, WEBM_CLUSTER):
            if kind == 0x1654ae6b:
                tracks = webm_video_tracks(body)
                streaming = False
            elif kind == WEBM_CLUSTER:
                streaming = body is None
                if body is not None:
                    for tag, block in webm_elements(body):
                        video |= webm_video_block(tag, block, tracks)
            elif streaming:
                video |= webm_video_block(kind, body, tracks)
        return video
    except (StopIteration, ValueError):
        return False


def visual_capture(name: str, data: bytes) -> bool:
    name = name.lower()
    if name.endswith(".png"):
        return png_payload(data)
    if name.endswith((".jpeg", ".jpg")):
        return jpeg_payload(data)
    if name.endswith(".gif"):
        return gif_payload(data)
    if name.endswith(".webm"):
        return webm_payload(data)
    return name.endswith((".mp4", ".mov")) and movie.has_video(data)


def valid_wav(data: bytes) -> bool:
    if int.from_bytes(data[4:8], "little") + 8 != len(data):
        return False
    try:
        with wave.open(io.BytesIO(data), "rb") as audio:
            frames = audio.getnframes()
            size = frames * audio.getnchannels() * audio.getsampwidth()
            return audio.getframerate() > 0 and frames > 0 and size == len(audio.readframes(frames))
    except (wave.Error, EOFError, ValueError, OSError, RuntimeError, struct.error):
        return False


def capture_path(path: str) -> bool:
    return os.path.basename(path) in ("journey.txt", "observations.txt", "recipient.wav") or path.lower().endswith(IMAGE + VIDEO)


def portable_capture_path(path: str) -> bool:
    """Allow 255 bytes per name and leave space for the review folder on hosts with 1024-byte paths."""
    return (len(os.fsencode(path)) <= 768 and "\ufffd" not in path
            and all(part and not part.startswith(".") and "\\" not in part and '"' not in part and part.isprintable()
                    and len(os.fsencode(part)) <= 255 for part in path.split("/")))


class CaptureBudget:
    """One budget per evidence tree, shared across all feature folders. The summary is separate."""
    def __init__(self):
        self.counts: Dict[str, int] = {}
        self.total = 0

    def reserve(self, path: str) -> str:
        folder = path.split("/", 1)[0]
        if self.counts.get(folder, 0) >= MAX_CAPTURES_PER_FEATURE:
            return "feature exceeds %d journey and media files" % MAX_CAPTURES_PER_FEATURE
        if self.total >= MAX_CAPTURES:
            return "evidence exceeds %d journey and media files" % MAX_CAPTURES
        self.counts[folder] = self.counts.get(folder, 0) + 1
        self.total += 1
        return ""


def file_info(path: str, data: bytes) -> Dict[str, Any]:
    info: Dict[str, Any] = {"path": path, "size": len(data)}
    name = os.path.basename(path)
    if name == "journey.txt":
        info["format"] = journey_format(data.decode("utf-8", errors="replace"))
    elif name == "observations.txt":
        if not readable_text(data.decode("utf-8", errors="replace")):
            return info
    elif visual_capture(name, data):
        info["visual"] = True
    elif name != "recipient.wav" or not valid_wav(data):
        return info
    info["digest"] = hashlib.sha256(data).hexdigest()
    return info


def journey_snapshot(folder: str, files: List[Dict[str, Any]]) -> Tuple[str, str]:
    """Bind the journey and its media to the bytes kept when this command completed."""
    mine = [f for f in files if f["path"].split("/", 1)[0] == folder and capture_path(f["path"])]
    if any("dropped" in f or not f.get("digest") for f in mine):
        return "", ""
    kept = {f["path"]: f for f in mine}
    record = kept.get(folder + "/journey.txt", {}).get("format")
    if not record or (record == "UI" and not any(f.get("visual") for f in kept.values())):
        return "", ""
    if record == "claim" and not any(os.path.basename(path) != "journey.txt" for path in kept):
        return "", ""
    entries = sorted((path, f["digest"]) for path, f in kept.items())
    return record, hashlib.sha256(json.dumps(entries).encode()).hexdigest()


def collect(evidence_root: str, dest: Optional[str], folders: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    """Copy evidence the proofs wrote into dest: regular files of a known safe type only (pictures, video, diagrams, text),
    no links, no dotfiles or dot folders (.env, .git), capped in size; text is scrubbed before it is copied.
    With folders, only those top-level folders are copied (the proofs a test-drive summary names) and no top-level file."""
    files = []
    total = 0
    budget = CaptureBudget()
    only = set(folders) if folders is not None else None
    if not os.path.isdir(evidence_root):
        return files
    for top, dirs, names in os.walk(evidence_root, followlinks=False):
        at_top = top == evidence_root
        links = {d for d in dirs if os.path.islink(os.path.join(top, d))}
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in links
                         and not (at_top and only is not None and d not in only))
        if at_top and only is not None:
            continue
        for name in sorted(names + list(links)):
            src = os.path.join(top, name)
            rel = os.path.relpath(src, evidence_root)
            if name.startswith("."):
                continue
            if os.path.islink(src):
                if capture_path(rel):
                    files.append({"path": rel, "dropped": "capture is a symbolic link"})
                continue
            if not name.lower().endswith(SAFE) and name != "recipient.wav":
                files.append({"path": rel, "dropped": "file type not kept as evidence"})
                continue
            raw = read_regular(src, MAX_FILE)
            if raw is None:
                if capture_path(rel) or os.path.isfile(src):
                    files.append({"path": rel, "dropped": "too large or not a plain file"})
                continue
            if name == "recipient.wav" and not valid_wav(raw):
                files.append({"path": rel, "dropped": "not a WAV recording"})
                continue
            if capture_path(rel) and not portable_capture_path(rel):
                files.append({"path": rel, "dropped": "capture path cannot be used in a review packet"})
                continue
            problem = budget.reserve(rel) if capture_path(rel) else ""
            if problem:
                files.append({"path": rel, "dropped": problem})
                continue
            if total + len(raw) > MAX_TOTAL:
                files.append({"path": rel, "dropped": "evidence folder is over its size cap"})
                continue
            total += len(raw)
            if name.lower().endswith(TEXT + (".svg",)):
                raw = secretguard.scrub(raw.decode("utf-8", errors="replace")).encode()
            if dest is not None:
                out = os.path.join(dest, rel)
                os.makedirs(os.path.dirname(out), exist_ok=True)
                with open(out, "wb") as handle:
                    handle.write(raw)
            files.append(file_info(rel, raw))
    return files


def kind_of(path: str) -> str:
    low = path.lower()
    for kind, ends in (("image", IMAGE), ("video", VIDEO), ("audio", (".wav",)), ("diagram", DIAGRAM)):
        if low.endswith(ends):
            return kind
    return "log"


def fenced(text: str, info: str = "") -> List[str]:
    """A code block whose fence is longer than any run of backticks inside, so the text cannot close it early."""
    longest = max((len(run) for run in _backtick_runs(text)), default=0)
    fence = "`" * max(3, longest + 1)
    return [fence + info, text, fence]


def _backtick_runs(text: str) -> List[str]:
    runs, current = [], ""
    for char in text:
        if char == "`":
            current += char
        elif current:
            runs.append(current)
            current = ""
    return runs + ([current] if current else [])


def excerpt(text: str, count: int = EXCERPT_LINES) -> str:
    return "\n".join(text.rstrip("\n").splitlines()[-count:])


def render_evidence(results: List[Dict[str, Any]], files: List[Dict[str, Any]], url_for: Callable[[str], str],
                    read_text: Callable[[str], Optional[str]], marker: str, who: str) -> str:
    """The short PR comment: one block per proof with its verdict and command, then its evidence by kind: pictures and
    Mermaid inline, video linked, text (logs, command output, JSON, Markdown) as its last lines inline plus a link."""
    lines = [marker, "### Evidence (%s)" % who, ""]
    if not results:
        lines.append("No feature proofs in kit-settings yet (`feature` rows).")
    for item in results:
        mark = "works" if item["ok"] else ("not run here" if item.get("skipped") else "**FAILS**")
        if missing_journey(item):
            mark = "command passed"
        tag = "required" if item["required"] else "advisory"
        extra = ", retried once (flaky)" if item.get("retried") else ""
        lines.append("**%s** (%s): %s%s" % (item["feature"], tag, mark, extra))
        if missing_journey(item):
            lines.append("**Feature evidence missing.** " + JOURNEY_HELP)
        if item.get("command"):
            lines.append("`%s`" % item["command"].replace("`", "'"))
        if item.get("seed") is not None:
            lines.append("seed %d, reproduce: `%s`" % (item["seed"], item["reproduce"]))
        if item.get("flaky"):
            lines.append("flagged flaky: its retries are over the limit; a backlog item any agent can fix")
        mine = [f for f in files if f["path"].split("/", 1)[0] == item["evidence_dir"] and "dropped" not in f]
        for f in mine:
            if missing_journey(item) and capture_path(f["path"]):
                continue
            kind = kind_of(f["path"])
            url = url_for(f["path"])
            if kind == "image":
                lines.append("![%s](%s)" % (os.path.basename(f["path"]), url))
            elif kind == "diagram" and f["path"].endswith(".mmd"):
                lines += ["```mermaid", (read_text(f["path"]) or "").strip(), "```"]
            elif kind == "log":
                text = read_text(f["path"])
                total = len(text.splitlines()) if text else 0
                shown = "last %d of %d lines" % (EXCERPT_LINES, total) if total > EXCERPT_LINES else "full file"
                lines.append("- [%s](%s) (%s):" % (os.path.basename(f["path"]), url, shown))
                if text and text.strip():
                    lines += fenced(excerpt(text))
            else:
                lines.append("- [%s](%s)" % (os.path.basename(f["path"]), url))
        if not item["ok"] and item.get("tail"):
            lines += ["```", "\n".join(item["tail"][-10:]), "```"]
        lines.append("")
    dropped = [f for f in files if "dropped" in f]
    for f in dropped:
        lines.append("- dropped %s: %s" % (f["path"], f["dropped"]))
    return secretguard.scrub("\n".join(lines)) + "\n"


AUTHOR_EVIDENCE_MARKER = "<!-- kit:author-evidence -->"
AUTHOR_SUMMARY = re.compile(r"<!-- kit:author-summary ([A-Za-z0-9+/=]+) -->")
AUTHOR_CHECKED = "author's proof on %s, checked by the Runner (not re-run)"


def author_summary_line(head: str, dirty: bool, evidence_commit: str, results: List[Dict[str, Any]]) -> str:
    """The machine-readable line in the author-evidence comment that the Runner judges a new feature row's proof by."""
    data = {"head": head, "dirty": dirty, "evidence_commit": evidence_commit,
            "results": [{"feature": r.get("feature"), "kind": r.get("kind"), "ok": bool(r.get("ok")),
                         "command": r.get("command") or "", "journey": r.get("journey"),
                         **({"capture": r["capture"]} if "capture" in r else {})} for r in results]}
    return "<!-- kit:author-summary %s -->" % base64.b64encode(json.dumps(data, sort_keys=True).encode()).decode()


def read_author_summary(comment_body: Optional[str]) -> Optional[Dict[str, Any]]:
    """That line's data, or None when the comment's last line is not one (a copy quoted in an evidence file earlier in
    the comment never counts) or it does not parse."""
    lines = (comment_body or "").replace("\r\n", "\n").strip().split("\n")
    match = AUTHOR_SUMMARY.fullmatch(lines[-1].strip())
    if not match:
        return None
    try:
        data = json.loads(base64.b64decode(match.group(1)).decode())
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("results"), list) else None


def author_feature_commands(base_settings: Optional[str], head_settings: Optional[str]) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Review all head commands. Only features missing from the base need author-only judgment."""
    before, after = _proof_rows(base_settings), _proof_rows(head_settings)
    commands = {name: _command(row) or "" for name, row in after.items() if row.kind == "feature"}
    return commands, {name: command for name, command in commands.items() if name not in before}


def published_captures(repo: str, commit: str, features: Iterable[str]) -> Dict[str, bytes]:
    """Reject overlarge listings before reading blobs. Include trees so even empty folders count."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        return {}
    folders = {evidence_folder(name) for name in features}
    listing = ["ls-tree", "-rtlz", commit, "--", "summary.json"]
    listing.extend(folder + "/" for folder in sorted(folders))

    def entries():
        for entry in gitutil.private_lines(listing, cwd=repo, max_nul_record_bytes=MAX_TREE_LINE_BYTES):
            meta, path = entry.split("\t", 1)
            mode, kind, blob, size = meta.split()
            yield path, mode, kind, blob, int(size) if kind == "blob" else 0

    def read_blob(blob, size):
        return gitutil.run_bytes(["cat-file", "blob", blob], cwd=repo, private=True).stdout

    return read_captures(folders, entries(), read_blob)


def read_captures(folders: Iterable[str], entries: Iterable[Tuple[str, str, str, str, int]],
                  read_blob: Callable[[str, int], bytes]) -> Dict[str, bytes]:
    """Apply the same budget to local Git and the fork API before reading any file."""
    allowed = set(folders)
    blobs = {}
    count = 0
    budget = CaptureBudget()
    invalid_folders = set()
    remaining = MAX_TOTAL
    try:
        for path, mode, kind, blob, size in entries:
            folder = path.split("/", 1)[0]
            if path != "summary.json":
                if folder not in allowed:
                    continue
                count += 1
                if count > MAX_EVIDENCE_ENTRIES:
                    return {}
                if not capture_path(path):
                    continue
            if path in blobs or not portable_capture_path(path) or not re.fullmatch(r"[0-9a-f]{40}", blob):
                return {}
            if mode != "100644" or kind != "blob" or not 0 < size <= MAX_FILE:
                if path == "summary.json":
                    return {}
                invalid_folders.add(folder)
                continue
            if path != "summary.json":
                if folder in invalid_folders or budget.reserve(path) or size > remaining:
                    invalid_folders.add(folder)
                    continue
                remaining -= size
            blobs[path] = (blob, size)
        captures = {}
        for path, (blob, size) in blobs.items():
            folder = path.split("/", 1)[0]
            if folder in invalid_folders:
                continue
            data = read_blob(blob, size)
            if len(data) != size:
                return {}
            if path != "summary.json" and "digest" not in file_info(path, data):
                invalid_folders.add(folder)
                continue
            captures[path] = data
    except (errors.KitError, OSError, ValueError, TypeError, KeyError):
        return {}
    return {path: data for path, data in captures.items() if path.split("/", 1)[0] not in invalid_folders}


def feature_results(results, allowed):
    """Only configured names can select a folder. Ambiguous or repeated claims earn no credit."""
    by_folder = {}
    for result in results:
        if not isinstance(result, dict) or result.get("kind") != "feature":
            continue
        name = result.get("feature")
        if not isinstance(name, str) or name not in allowed:
            continue
        folder = evidence_folder(name)
        by_folder[folder] = None if folder in by_folder else result
    return by_folder


def verified_journeys(number: int, head: str, captures: Dict[str, bytes], expected: Iterable[str],
                      reported: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Tuple[str, str]]:
    """Match the bytes to the published snapshot and, when supplied, the result recorded outside the capture folder."""
    try:
        run = json.loads(captures.get("summary.json", b""))
    except (ValueError, RecursionError):
        return {}
    if not isinstance(run, dict) or run.get("pr") != number or run.get("head") != head or not isinstance(run.get("results"), list):
        return {}
    allowed = set(expected)
    by_folder = feature_results(run["results"], allowed)
    claims = feature_results(reported, allowed) if reported is not None else by_folder
    files = {}
    for path, data in captures.items():
        folder = path.split("/", 1)[0]
        if by_folder.get(folder):
            files.setdefault(folder, []).append(file_info(path, data))
    verified = {}
    for folder, result in by_folder.items():
        if not result or result.get("ok") is not True or result.get("evidence_dir") != folder:
            continue
        claim = claims.get(folder)
        if not claim or claim.get("ok") is not True or any(claim.get(k) != result.get(k) for k in ("feature", "command", "journey")):
            continue
        if "capture" in claim and claim["capture"] != result.get("capture"):
            continue
        record, digest = journey_snapshot(folder, files.get(folder, []))
        if record and record == result.get("journey") and digest == result.get("capture"):
            verified[result["feature"]] = (result.get("command"), record)
    return verified


def review_evidence(number: int, head: str, captures: Dict[str, bytes], results: List[Dict[str, Any]],
                    commands: Dict[str, str]) -> Tuple[str, Optional[Dict[str, bytes]]]:
    """Build both the review index and its folders from the same verified feature runs."""
    reported = feature_results(results, commands)
    if not reported:
        return "", None
    verified = verified_journeys(number, head, captures, commands, results)
    folders = set()
    lines = []
    for folder, result in reported.items():
        if result and result["feature"] in verified and verified[result["feature"]][0] == commands[result["feature"]]:
            folders.add(folder)
            lines.append("%s (%s) passed on %s. Read %s/." % (result["feature"], result["command"], head[:10], folder))
        else:
            lines.append("%s has no verified capture for this run. Check manually." % folder)
    return "\n".join(lines) + "\n", {path: data for path, data in captures.items() if path.split("/", 1)[0] in folders}


def judge_author_proofs(new_rows: Dict[str, str], summary: Optional[Dict[str, Any]],
                        changed_since: Callable[[str], Optional[List[str]]],
                        verified: Dict[str, Tuple[str, str]], *, fork_unavailable: bool = False) -> Dict[str, Tuple[bool, str]]:
    """For each feature row new in the PR, which main's kit-settings cannot give the Runner yet: (counts, why), judged
    from the author's posted test-drive without running it. It counts only when that run is fresh for the PR head (an
    ancestor, clean tree, only docs changed since), its evidence commit was published, and the feature passed with
    exactly the command the new row names. The row is in kit-settings, so the Owner approves that command anyway."""
    judged = {}
    for name, command in sorted(new_rows.items()):
        problem = _author_problem(name, command, summary, changed_since, verified, fork_unavailable)
        judged[name] = (not problem, problem or AUTHOR_CHECKED % str((summary or {}).get("head", ""))[:7])
    return judged


def _author_problem(name: str, command: str, summary: Optional[Dict[str, Any]],
                    changed_since: Callable[[str], Optional[List[str]]], verified: Dict[str, Tuple[str, str]],
                    fork_unavailable: bool) -> str:
    if not summary:
        return "the author posted no test-drive evidence for it"
    if summary.get("dirty"):
        return "the author's test-drive ran with uncommitted changes"
    if not is_fresh(summary, changed_since):
        return "the author's test-drive ran on %s, and the code changed since" % str(summary.get("head", "?"))[:7]
    if not re.fullmatch(r"[0-9a-f]{40}", str(summary.get("evidence_commit", ""))):
        return "the author's test-drive records no published evidence commit"
    matches = [r for r in summary["results"] if isinstance(r, dict) and r.get("feature") == name and r.get("kind") == "feature"]
    if not matches:
        return "the author's test-drive did not run it"
    if len(matches) != 1:
        return "the author posted duplicate results for this feature"
    result = matches[0]
    if result.get("command") != command:
        ran = str(result.get("command")).replace("`", "'")
        return "the author ran `%s`, but the new row's proof is `%s`" % (ran, command.replace("`", "'"))
    if not result.get("ok"):
        return "it failed in the author's test-drive"
    if missing_journey(result):
        return "no complete proof record was published. " + JOURNEY_HELP
    if fork_unavailable:
        return ("the Runner could not read the private fork. A review copy alone cannot verify the run. "
                "Ask the Owner to check the original evidence or the Runner's access.")
    if verified.get(name) != (command, result["journey"]):
        return "the published files could not verify this run. Run kit test-drive and kit pr again"
    return ""


SIGNERS = {"gatekeeper": "kit-gatekeeper", "agent": "kit-agent"}


def evidence_ref(number: int) -> str:
    return "refs/kit/evidence/pr-%d" % number


def publish_evidence(git_dir: str, number: int, evidence_root: str, results: List[Dict[str, Any]], signer: str,
                     push: Callable[[str], None], folders: Optional[Iterable[str]] = None, head: str = "") -> Dict[str, Any]:
    """The one evidence step for the Runner and `kit pr`: copy the proofs' evidence (scrubbed, capped) into a commit
    signed by `signer` (a SIGNERS key), point refs/kit/evidence/pr-<n> at it in git_dir and push that ref with `push`.
    Returns {commit, ref, files}; nothing when there is no proof. A failed copy, commit or push returns {error} instead
    of raising, so the caller still finishes and says the evidence was not published."""
    if not results:
        return {}
    name = SIGNERS[signer]
    dest = tempfile.mkdtemp(prefix="kit-evidence-")
    index = dest + ".index"
    try:
        files = collect(evidence_root, dest, folders)
        repo = gitutil.out(["rev-parse", "--absolute-git-dir"], cwd=git_dir)
        env = {"GIT_INDEX_FILE": index}
        git = ["--git-dir", repo, "--work-tree", dest]
        gitutil.run(git + ["add", "--", "."], cwd=dest, env=env)
        staged_tree = gitutil.out(git + ["write-tree"], cwd=dest, env=env)
        staged = published_captures(git_dir, staged_tree, [item["feature"] for item in results])
        for entry in files:
            if entry.get("digest") and (entry["path"] not in staged or
                                        hashlib.sha256(staged[entry["path"]]).hexdigest() != entry["digest"]):
                entry["dropped"] = "Git omitted or changed this capture. Check excludes and filters."
        for item in results:
            if item.get("kind") == "feature" and item.get("ok"):
                snapshot = journey_snapshot(evidence_folder(item["feature"]), files)
                if snapshot != (item.get("journey"), item.get("capture")):
                    item.update(journey="", capture="")
        summary = json.dumps({"pr": number, "head": head, "results": results}, indent=1)
        if len(summary) > MAX_FILE:
            raise errors.KitError("the generated summary exceeds the evidence file size limit")
        blob = gitutil.run(["hash-object", "-w", "--stdin"], cwd=repo, input_text=summary).stdout.strip()
        gitutil.run(git + ["update-index", "--add", "--cacheinfo", "100644,%s,summary.json" % blob], cwd=dest, env=env)
        tree = gitutil.out(git + ["write-tree"], cwd=dest, env=env)
        who = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": name + "@localhost",
               "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": name + "@localhost"}
        commit = gitutil.out(["--git-dir", repo, "commit-tree", tree, "-m", "evidence for PR #%d" % number], cwd=dest, env=who)
        ref = evidence_ref(number)
        gitutil.run(["--git-dir", repo, "update-ref", ref, commit], cwd=dest)
        push("+%s:%s" % (ref, ref))
        return {"commit": commit, "ref": ref, "files": files}
    except (errors.KitError, OSError) as exc:
        return {"error": "evidence not published: %s" % secretguard.scrub(str(exc))[:300]}
    finally:
        shutil.rmtree(dest, ignore_errors=True)
        if os.path.exists(index):
            os.unlink(index)


def save_summary(evidence_root: str, results: List[Dict[str, Any]], head: str = "", dirty: bool = False) -> str:
    os.makedirs(evidence_root, exist_ok=True)
    path = os.path.join(evidence_root, "summary.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"results": results, "at": time.time(), "head": head, "dirty": dirty}, handle, indent=1)
    return path


def body_section(summary: Optional[Dict[str, Any]], fresh: bool, comment_url: str = "") -> List[str]:
    """Show the author's results only when readers can inspect the published proof."""
    lines = [TESTING_HEADING, "", "Runner results pending. " + RUNNER_RESULTS, ""]
    if not summary or not summary.get("results"):
        return lines + ["No author test results were supplied.", ""]
    if not fresh:
        return lines + ["Stale: it ran on another commit or with uncommitted changes. Run `kit test-drive` again.", ""]
    if not comment_url:
        return lines + ["The author's evidence is unavailable.", ""]
    lines.extend(["[View the author's test output and files](%s)" % comment_url, ""])
    for line in verdict_lines(summary.get("results") or []):
        lines.append("- " + line if not line.startswith("  ") else "  " + line.strip())
    return lines + [""]


def fence_after(line: str, fence: str) -> str:
    """A closing fence must match the opener and be at least as long."""
    if fence:
        return "" if re.fullmatch(re.escape(fence[0]) + "{%d,}" % len(fence), line.strip()) else fence
    opening = re.match(r"(`{3,}|~{3,})", line.lstrip())
    return opening.group() if opening else ""


def handwritten_evidence(previous: str) -> List[str]:
    """Keep author additions under the testing heading, separate from refreshed result lines."""
    after_session = previous.replace("\r\n", "\n").partition("\nsession:")[2]
    section = after_session.partition("\n" + TESTING_HEADING + "\n")[2]
    notes = []
    fence = ""
    for line in section.splitlines():
        if not fence:
            if line.startswith("## "):
                break
            if line.rstrip().endswith((RUNNER_RESULTS, AUTHOR_RESULT)) or line.startswith(RUNNER_RESULTS):
                continue
        fence = fence_after(line, fence)
        notes.append(line)
    return "\n".join(notes).strip().splitlines()


def result_stamp(record: Dict[str, Any]) -> str:
    return "<!-- kit:result %s %s -->" % (record["base"], record["pr_head"])


def runner_results(repo: str, gatekeeper: str, number: int, record: Dict[str, Any], comments: List[Dict[str, Any]]) -> str:
    """Use the latest Gatekeeper comments only when they describe this exact head and base."""
    links = []
    bot = gatekeeper.lower()
    if not bot.endswith(github.APP_SUFFIX):
        bot += github.APP_SUFFIX
    for marker, label in ((STATUS_MARKER, "Full check results"), (EVIDENCE_MARKER, "Runner proof and files")):
        if marker == EVIDENCE_MARKER and "proofs" in record and not record["proofs"]:
            continue
        comment = next((c for c in reversed(comments) if c["author"].lower() == bot
                        and github.starts_with_marker(c["body"], marker)), None)
        if comment and not comment.get("tampered") and comment["body"].rstrip().endswith(result_stamp(record)):
            links.append("[%s](%s)" % (label, preflight.comment_url(repo, number, comment["id"])))
    return " · ".join(links)


def with_runner_results(body: str, results: str) -> str:
    """Replace only the Runner's line. Older and automated PRs may have no testing section yet."""
    line = results + " " + RUNNER_RESULTS
    lines = body.splitlines()
    for index, existing in enumerate(lines):
        if existing.endswith(RUNNER_RESULTS) or existing.startswith(RUNNER_RESULTS):
            lines[index] = line
            break
    else:
        if TESTING_HEADING in lines:
            start = lines.index(TESTING_HEADING) + 1
            lines[start:start] = ["", line]
        else:
            span = preflight.section_span(lines)
            start = span[0] if span else len(lines)
            lines[start:start] = [TESTING_HEADING, "", line, ""]
    return "\n".join(lines) + "\n"


DOC_ONLY = ("docs/", "changelog.d/")


def is_fresh(summary: Optional[Dict[str, Any]], changed_since: Callable[[str], Optional[List[str]]]) -> bool:
    """The author's test-drive still describes HEAD: it ran on a clean tree, and since then only docs changed
    (overview fingerprints, the changelog entry). changed_since(commit) lists paths changed from it to HEAD, or None."""
    if not summary or summary.get("dirty") or not summary.get("head"):
        return False
    changed = changed_since(summary["head"])
    return changed is not None and all(p.startswith(DOC_ONLY) for p in changed)


def load_summary(root: str) -> Optional[Dict[str, Any]]:
    path = os.path.join(root, EVIDENCE_DIR, "summary.json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except ValueError:
        raise errors.KitError("%s is not valid JSON; run `kit test-drive` again" % path)
