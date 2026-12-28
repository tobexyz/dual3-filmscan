"""Minimal reader/writer for binary PNM (P5 grey, P6 colour), 8 and 16 bit.

scanimage writes 16 bit PNM as big-endian samples; the returned arrays are
uint16 for maxval > 255 and uint8 otherwise, shape (h, w, 3) or (h, w).
"""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np


class PnmError(ValueError):
    pass


def _tokens(data: bytes, count: int) -> tuple[list[bytes], int]:
    """Read `count` header tokens (skipping # comments); return them and the
    offset of the first raster byte."""
    pos = 0
    out: list[bytes] = []
    n = len(data)
    while len(out) < count:
        while pos < n and data[pos:pos + 1].isspace():
            pos += 1
        if pos >= n:
            raise PnmError("truncated PNM header")
        if data[pos:pos + 1] == b"#":
            while pos < n and data[pos:pos + 1] not in (b"\n", b"\r"):
                pos += 1
            continue
        m = re.compile(rb"\S+").match(data, pos)
        assert m
        out.append(m.group())
        pos = m.end()
    return out, pos + 1  # exactly one whitespace byte after the last token


def parse_pnm(data: bytes) -> np.ndarray:
    if data[:2] not in (b"P5", b"P6"):
        raise PnmError("not a binary PNM (need P5 or P6)")
    channels = 3 if data[:2] == b"P6" else 1
    tok, off = _tokens(data, 4)
    try:
        w, h, maxval = int(tok[1]), int(tok[2]), int(tok[3])
    except ValueError as exc:
        raise PnmError("bad PNM header") from exc
    if not 0 < maxval < 65536 or w <= 0 or h <= 0:
        raise PnmError("bad PNM header values")
    dtype = np.dtype(">u2") if maxval > 255 else np.dtype("u1")
    need = w * h * channels * dtype.itemsize
    raster = data[off:off + need]
    if len(raster) != need:
        raise PnmError(f"PNM raster too short: {len(raster)} of {need} bytes")
    arr = np.frombuffer(raster, dtype=dtype)
    arr = arr.reshape((h, w, channels) if channels == 3 else (h, w))
    return arr.astype(np.uint16 if maxval > 255 else np.uint8)


def read_pnm(path: str | Path) -> np.ndarray:
    return parse_pnm(Path(path).read_bytes())


def write_pnm(path: str | Path, arr: np.ndarray) -> None:
    if arr.dtype not in (np.uint8, np.uint16):
        raise PnmError("write_pnm needs uint8 or uint16")
    if arr.ndim == 2:
        magic, channels = b"P5", 1
    elif arr.ndim == 3 and arr.shape[2] == 3:
        magic, channels = b"P6", 3
    else:
        raise PnmError("write_pnm needs (h, w) or (h, w, 3)")
    h, w = arr.shape[:2]
    maxval = 255 if arr.dtype == np.uint8 else 65535
    body = arr.astype(">u2").tobytes() if arr.dtype == np.uint16 else arr.tobytes()
    Path(path).write_bytes(magic + f"\n{w} {h}\n{maxval}\n".encode() + body)
