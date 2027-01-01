"""Bounded structural checks for video samples in MP4 and QuickTime captures."""
import struct
from bisect import bisect_right


def uint(data, offset):
    return struct.unpack_from(">I", data, offset)[0]


def boxes(data):
    offset = 0
    while offset < len(data):
        size, kind = struct.unpack_from(">I4s", data, offset)
        header = 8
        if size == 1:
            size = struct.unpack_from(">Q", data, offset + 8)[0]
            header = 16
        elif size == 0:
            size = len(data) - offset
        if size < header or size > len(data) - offset:
            raise ValueError("box exceeds its container")
        yield offset, kind, data[offset + header:offset + size]
        offset += size


def children(data, wanted):
    return {kind: body for _, kind, body in boxes(data) if kind in wanted}


def in_media(media, start, size):
    index = bisect_right(media, (start, float("inf"))) - 1
    return index >= 0 and size > 0 and start + size <= media[index][1]


def sample_table(table, descriptions, media):
    """Map chunks to their samples. Bound every loop by the table bytes, including constant-size runs."""
    sizes, runs = table[b"stsz"], table[b"stsc"]
    fixed, total = struct.unpack_from(">II", sizes, 4)
    offsets, width = (table[b"co64"], 8) if b"co64" in table else (table[b"stco"], 4)
    chunks = uint(offsets, 4)
    if not chunks or len(offsets) != 8 + width * chunks or len(sizes) != 12 + (0 if fixed else 4 * total):
        return False
    if len(runs) != 8 + 12 * uint(runs, 4) or uint(runs, 8) != 1:
        return False
    used = 0
    for pos in range(8, len(runs), 12):
        first, count, entry = struct.unpack_from(">III", runs, pos)
        stop = uint(runs, pos + 12) if pos + 12 < len(runs) else chunks + 1
        if not first < stop <= chunks + 1 or not count or entry not in descriptions:
            return False
        for chunk in range(first - 1, stop - 1):
            offset = 8 + width * chunk
            start = int.from_bytes(offsets[offset:offset + width], "big")
            if used + count > total:
                return False
            length = fixed * count if fixed else sum(uint(sizes, 12 + 4 * i) for i in range(used, used + count))
            if not in_media(media, start, length):
                return False
            used += count
    return used == total


def video_track(track, tracks):
    info = children(track, {b"mdia", b"tkhd"})
    if b"mdia" not in info:
        return
    stream = children(info[b"mdia"], {b"hdlr", b"minf"})
    if stream.get(b"hdlr", b"")[8:12] != b"vide":
        return
    header = info[b"tkhd"]
    track_id = uint(header, 20 if uint(header, 0) >> 24 == 1 else 12)
    samples = children(stream[b"minf"], {b"stbl"})[b"stbl"]
    table = children(samples, {b"stsd", b"stsc", b"stsz", b"stco", b"co64"})
    entries = table[b"stsd"]
    descriptions = set()
    count = 0
    for count, (_, _, entry) in enumerate(boxes(entries[8:]), 1):
        if len(entry) >= 78 and all(struct.unpack_from(">HH", entry, 24)):
            descriptions.add(count)
    if track_id and count == uint(entries, 4) and descriptions:
        tracks[track_id] = (table, descriptions)


def fragment_samples(fragment, offset, tracks, defaults, media):
    """Follow each track run's offset and explicit or inherited sample sizes."""
    header = children(fragment, {b"tfhd"})[b"tfhd"]
    flags, track_id = struct.unpack_from(">II", header)
    if track_id not in tracks:
        return False
    entry, fixed = defaults[track_id]
    base = struct.unpack_from(">Q", header, 8)[0] if flags & 1 else offset
    pos = 16 if flags & 1 else 8
    if flags & 2:
        entry = uint(header, pos)
        pos += 4
    if entry not in tracks[track_id][1]:
        raise ValueError("unknown sample description")
    if flags & 16:
        fixed = uint(header, pos + (4 if flags & 8 else 0))
    start = base
    found = False
    for _, kind, run in boxes(fragment):
        if kind != b"trun":
            continue
        flags, count = struct.unpack_from(">II", run)
        if flags & 1:
            start = base + struct.unpack_from(">i", run, 8)[0]
        pos = 8 + (4 if flags & 1 else 0) + (4 if flags & 4 else 0)
        stride = 4 * bin(flags & 0xF00).count("1")
        if len(run) != pos + stride * count:
            raise ValueError("incomplete sample run")
        size = fixed * count
        if flags & 0x200:
            size = sum(uint(run, i) for i in range(pos + (4 if flags & 0x100 else 0), len(run), stride))
        if not in_media(media, start, size):
            raise ValueError("sample run outside media")
        start += size
        found = True
    return found


def has_video(data: bytes) -> bool:
    """Require a video track whose sample table refers to complete data inside mdat boxes."""
    if data[4:8] != b"ftyp":
        return False
    try:
        media = []
        movie = b""
        for offset, kind, payload in boxes(memoryview(data)):
            if kind == b"ftyp" and len(payload) < 8:
                return False
            if kind == b"moov":
                movie = payload
            if kind == b"mdat" and payload:
                end = offset + (16 if uint(data, offset) == 1 else 8) + len(payload)
                media.append((end - len(payload), end))
        tracks, defaults = {}, {}
        for _, kind, body in boxes(movie):
            if kind == b"trak":
                video_track(body, tracks)
            if kind == b"mvex":
                for _, key, entry in boxes(body):
                    if key == b"trex":
                        defaults[uint(entry, 4)] = (uint(entry, 8), uint(entry, 16))
        found = False
        for table, descriptions in tracks.values():
            if uint(table[b"stsz"], 8):
                if not sample_table(table, descriptions, media):
                    return False
                found = True
        for offset, kind, group in boxes(memoryview(data)):
            if kind == b"moof":
                for _, key, fragment in boxes(group):
                    if key == b"traf" and fragment_samples(fragment, offset, tracks, defaults, media):
                        found = True
        return found
    except (KeyError, ValueError, struct.error):
        return False
