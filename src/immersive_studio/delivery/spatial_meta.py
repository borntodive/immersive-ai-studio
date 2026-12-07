"""Inject Spherical Video V2 metadata (st3d / sv3d) into MP4 files.

Implements the open spatial-media RFC (github.com/google/spatial-media,
docs/spherical-video-v2-rfc.md) without external tools: the boxes are appended
to the first video sample entry, ancestor box sizes are updated, and chunk
offsets (stco/co64) are shifted when ``moov`` precedes ``mdat`` (faststart).
Players such as Meta Quest TV/Browser, YouTube and VLC then present the file as
VR180 / VR360 mono or stereo.
"""
from __future__ import annotations

import struct
from pathlib import Path

CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"udta"}
VIDEO_ENTRIES = {b"avc1", b"avc3", b"hvc1", b"hev1"}
STEREO_MODES = {"mono": 0, "top_bottom": 1, "left_right": 2}


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def _full(kind: bytes, payload: bytes, version: int = 0, flags: int = 0) -> bytes:
    return _box(kind, struct.pack(">I", (version << 24) | flags) + payload)


def spherical_boxes(stereo_mode: str, fov: int) -> bytes:
    st3d = _full(b"st3d", struct.pack(">B", STEREO_MODES[stereo_mode]))
    svhd = _full(b"svhd", b"immersive-ai-studio\x00")
    prhd = _full(b"prhd", struct.pack(">iii", 0, 0, 0))
    if fov == 360:
        bounds = (0, 0, 0, 0)
    elif fov == 180:  # crop a quarter of the 360 range on each side
        q = 0x40000000
        bounds = (0, 0, q, q)
    else:
        raise ValueError("fov must be 180 or 360")
    equi = _full(b"equi", struct.pack(">IIII", *bounds))
    sv3d = _box(b"sv3d", svhd + _box(b"proj", prhd + equi))
    return st3d + sv3d


def _iter(buf: bytes, start: int, end: int):
    i = start
    while i + 8 <= end:
        size, kind = struct.unpack(">I4s", buf[i:i + 8])
        hdr = 8
        if size == 1:
            size = struct.unpack(">Q", buf[i + 8:i + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - i
        yield i, size, hdr, kind
        i += size


def _find_video_entry(buf: bytes, start: int, end: int, path: list[int]) -> tuple[list[int], int, int] | None:
    for off, size, hdr, kind in _iter(buf, start, end):
        if kind in CONTAINERS:
            r = _find_video_entry(buf, off + hdr, off + size, path + [off])
            if r:
                return r
        elif kind == b"stsd":
            # FullBox (4) + entry_count (4), then sample entries
            for eoff, esize, _, ekind in _iter(buf, off + hdr + 8, off + size):
                if ekind in VIDEO_ENTRIES:
                    return path + [off], eoff, esize
    return None


def inject(path: str | Path, stereo_mode: str, fov: int) -> Path:
    path = Path(path)
    buf = bytearray(path.read_bytes())
    top = list(_iter(buf, 0, len(buf)))
    moov = next((b for b in top if b[3] == b"moov"), None)
    mdat = next((b for b in top if b[3] == b"mdat"), None)
    if moov is None or mdat is None:
        raise ValueError("not an MP4 with moov/mdat")
    found = _find_video_entry(buf, moov[0] + moov[2], moov[0] + moov[1], [moov[0]])
    if not found:
        raise ValueError("no video sample entry found")
    ancestors, eoff, esize = found
    entry_end = eoff + esize
    if b"sv3d" in bytes(buf[eoff:entry_end]):
        return path  # idempotent
    extra = spherical_boxes(stereo_mode, fov)
    delta = len(extra)
    buf[entry_end:entry_end] = extra
    for off in ancestors + [eoff]:
        size = struct.unpack(">I", buf[off:off + 4])[0]
        if size == 1:
            raise ValueError("64-bit box sizes in moov are not supported")
        struct.pack_into(">I", buf, off, size + delta)
    if moov[0] < mdat[0]:  # media data moved forward by delta
        new_moov_end = moov[0] + moov[1] + delta
        _shift_chunk_offsets(buf, moov[0] + moov[2], new_moov_end, delta)
    path.write_bytes(bytes(buf))
    return path


def _shift_chunk_offsets(buf: bytearray, start: int, end: int, delta: int) -> None:
    for off, size, hdr, kind in _iter(buf, start, end):
        if kind in CONTAINERS:
            _shift_chunk_offsets(buf, off + hdr, off + size, delta)
        elif kind in (b"stco", b"co64"):
            n = struct.unpack(">I", buf[off + hdr + 4:off + hdr + 8])[0]
            p = off + hdr + 8
            fmt, w = (">I", 4) if kind == b"stco" else (">Q", 8)
            for k in range(n):
                v = struct.unpack(fmt, buf[p + k * w:p + (k + 1) * w])[0]
                struct.pack_into(fmt, buf, p + k * w, v + delta)
