"""The roller: keeps docs/CHANGELOG.md small by moving the oldest dated entries to docs/changelog/<first>_to_<last>.md.

Reused from the old kit's roll_changelog.py, as pure functions over text so the runner can call it while it builds the
candidate tree (same tree in, same files out). Entries are never cut; each archive file stays under ARCHIVE_FILE_BYTES
unless one entry alone is bigger.
"""
import re
from typing import Dict, Iterable, List, Tuple

MAX_BYTES = 80_000
TARGET_BYTES = 40_000
ARCHIVE_FILE_BYTES = 45_000
ENTRY_HEADING = re.compile(r"## (20\d\d-\d\d-\d\d)")
POINTER_START = "This file holds the newest entries only."


def pointer(archive_folder: str) -> str:
    return ("This file holds the newest entries only. Older entries are in `%s/`, one file per run of dates "
            "(`<first date>_to_<last date>.md`). The roller moves the oldest entries there when this file passes %d KB.\n\n"
            % (archive_folder, MAX_BYTES // 1000))


def split_entries(text: str) -> Tuple[str, List[str]]:
    lines = text.split("\n")
    starts = [i for i, line in enumerate(lines) if ENTRY_HEADING.match(line)]
    if not starts:
        return text, []
    preamble = "\n".join(lines[: starts[0]])
    entries = ["\n".join(lines[a:b]).rstrip("\n") + "\n" for a, b in zip(starts, starts[1:] + [len(lines)])]
    return preamble, entries


def entry_date(entry: str) -> str:
    return ENTRY_HEADING.match(entry).group(1)


def size(entries: Iterable[str]) -> int:
    return sum(len(entry.encode()) for entry in entries)


def shift_relative_links(text: str, prefix: str) -> str:
    def fix(match):
        target = match.group(2)
        if re.match(r"(https?:|mailto:|#|/)", target):
            return match.group(0)
        return "%s%s%s)" % (match.group(1), prefix, target)
    return re.sub(r"(\]\()([^)]+)\)", fix, text)


def chunk_oldest_first(entries_newest_first: List[str], file_bytes: int) -> List[List[str]]:
    chunks, current, current_bytes = [], [], 0
    for entry in reversed(entries_newest_first):
        entry_bytes = len(entry.encode())
        if current and current_bytes + entry_bytes > file_bytes:
            chunks.append(current)
            current, current_bytes = [], 0
        current.append(entry)
        current_bytes += entry_bytes
    if current:
        chunks.append(current)
    return [list(reversed(chunk)) for chunk in chunks]


def entries_to_move(entries: List[str], max_bytes: int = MAX_BYTES, target_bytes: int = TARGET_BYTES) -> int:
    if size(entries) <= max_bytes:
        return 0
    kept, kept_bytes = 0, 0
    for entry in entries:
        entry_bytes = len(entry.encode())
        if kept_bytes + entry_bytes > target_bytes and kept > 0:
            break
        kept += 1
        kept_bytes += entry_bytes
    return len(entries) - kept


def archive_name(chunk: List[str], existing: Iterable[str]) -> str:
    base = "%s_to_%s" % (entry_date(chunk[-1]), entry_date(chunk[0]))
    name, number, taken = base + ".md", 2, set(existing)
    while name in taken:
        name, number = "%s-%d.md" % (base, number), number + 1
    return name


def roll(text: str, existing_archive_names: Iterable[str], archive_folder: str = "docs/changelog",
         title: str = "Changelog", main_name: str = "CHANGELOG.md", max_bytes: int = MAX_BYTES,
         target_bytes: int = TARGET_BYTES) -> Tuple[str, Dict[str, str]]:
    """(new text, {archive file name: text}); unchanged and empty when within the limit."""
    preamble, entries = split_entries(text)
    move = entries_to_move(entries, max_bytes, target_bytes)
    if move == 0:
        return text, {}
    kept, moved = entries[:-move], entries[-move:]
    archives, names = {}, set(existing_archive_names)
    for chunk in chunk_oldest_first(moved, ARCHIVE_FILE_BYTES):
        name = archive_name(chunk, names)
        names.add(name)
        header = ("# %s %s to %s\n\nNewest first. The newest entries are in [%s](../%s).\n\n"
                  % (title, entry_date(chunk[-1]), entry_date(chunk[0]), main_name, main_name))
        archives[name] = header + shift_relative_links("\n".join(chunk), "../")
    intro = preamble.split(POINTER_START)[0].rstrip("\n") if POINTER_START in preamble else preamble.rstrip("\n")
    return intro + "\n\n" + pointer(archive_folder) + "\n".join(kept), archives
