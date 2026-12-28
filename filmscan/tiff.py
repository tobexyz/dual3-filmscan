"""Tiny writer for uncompressed 16 bit TIFF (Pillow cannot write 16 bit RGB)."""
from __future__ import annotations

import struct
from pathlib import Path

import numpy as np

SHORT, LONG, RATIONAL, UNDEFINED = 3, 4, 5, 7


def write_tiff16(path: str | Path, arr: np.ndarray, dpi: int = 2820,
                 grey: bool = False, icc: bytes | None = None) -> None:
    """Write uint16 (h, w, 3) as RGB, or with grey=True channel 0 as grey."""
    if arr.dtype != np.uint16 or arr.ndim != 3 or arr.shape[2] != 3:
        raise ValueError("need uint16 (h, w, 3)")
    if grey:
        arr = arr[..., 0]
    h, w = arr.shape[:2]
    spp = 1 if grey else 3
    data = np.ascontiguousarray(arr).astype("<u2").tobytes()

    extra = b""        # out-of-line values, placed after the IFD
    entries = []       # (tag, type, count, value-or-offset-marker)

    def blob(b: bytes) -> int:
        nonlocal extra
        off = len(extra)
        extra += b + (b"\0" if len(b) % 2 else b"")
        return off

    bits = [blob(struct.pack("<3H", 16, 16, 16))] if not grey else None
    res = blob(struct.pack("<2I", dpi, 1))
    iccoff = blob(icc) if icc else None
    n = 12 + (1 if icc else 0)
    ifd_size = 2 + 12 * n + 4
    base = 8 + ifd_size                      # offset of `extra`
    data_off = base + len(extra)

    def ent(tag, typ, cnt, val, ool=False):
        entries.append((tag, typ, cnt, val + base if ool else val))

    ent(256, LONG, 1, w)
    ent(257, LONG, 1, h)
    if grey:
        ent(258, SHORT, 1, 16)
    else:
        ent(258, SHORT, 3, bits[0], True)
    ent(259, SHORT, 1, 1)                    # no compression
    ent(262, SHORT, 1, 1 if grey else 2)     # black-is-zero / RGB
    ent(273, LONG, 1, data_off)
    ent(277, SHORT, 1, spp)
    ent(278, LONG, 1, h)
    ent(279, LONG, 1, len(data))
    ent(282, RATIONAL, 1, res, True)
    ent(283, RATIONAL, 1, res, True)
    ent(296, SHORT, 1, 2)                    # inches
    if icc:
        ent(34675, UNDEFINED, len(icc), iccoff, True)
    assert len(entries) == n

    out = bytearray(b"II*\x00" + struct.pack("<I", 8))
    out += struct.pack("<H", n)
    for tag, typ, cnt, val in sorted(entries):
        out += struct.pack("<HHII", tag, typ, cnt, val)
    out += struct.pack("<I", 0)
    out += extra
    Path(path).write_bytes(bytes(out) + data)
