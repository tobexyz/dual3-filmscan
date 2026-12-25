"""Strip level processing: raw PNM files -> JPEGs, with strip-wide film base and levels."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import Image

from . import imaging
from .pnm import read_pnm
from .tiff import write_tiff16

SUBSAMPLE = 8


@dataclass
class DevelopOptions:
    film: str = "color-neg"
    extra_rotation: int = 0                      # degrees cw, after the fixed 90
    frame_rotation: dict[int, int] = field(default_factory=dict)
    flip: bool = False                           # mirror left-right, after rotating
    frame_flip: dict[int, bool] = field(default_factory=dict)  # per frame, overrides flip
    base: tuple[float, float, float] | None = None  # raw 16-bit values
    base_pct: float = 99.0
    levels_scope: str = "strip"                  # "strip" or "frame"
    low_pct: float = 0.5
    high_pct: float = 99.5
    target_mid: float = 0.45
    auto_tone: bool | None = None   # None: on for negatives, off for slides
    quality: int = 95
    tiff16: bool = False                         # also write 16 bit TIFFs
    dpi: int = 2820


def _srgb_icc() -> bytes | None:
    try:
        from PIL import ImageCms
        return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    except Exception:  # lcms missing: write without profile
        return None


def load_rotated(path: Path) -> np.ndarray:
    """Read a raw scan and apply the fixed 90 degree clockwise rotation."""
    raw = read_pnm(path)
    if raw.ndim != 3:
        raise ValueError(f"{path}: need a colour scan")
    return imaging.rotate(imaging.to_float(raw), 1)


def frame_turns(index: int, opt: DevelopOptions) -> int:
    deg = opt.frame_rotation.get(index, opt.extra_rotation)
    if deg % 90:
        raise ValueError("rotation must be a multiple of 90")
    return deg // 90


def save_jpeg(rgb: np.ndarray, path: Path, quality: int, dpi: int,
              grey: bool = False) -> None:
    if grey:
        # black and white: a real single-channel JPEG (no profile needed)
        Image.fromarray(np.ascontiguousarray(rgb[..., 0]), "L").save(
            path, "JPEG", quality=quality, dpi=(dpi, dpi))
        return
    kwargs: dict = dict(quality=quality, subsampling=0, dpi=(dpi, dpi))
    icc = _srgb_icc()
    if icc:
        kwargs["icc_profile"] = icc
    Image.fromarray(rgb, "RGB").save(path, "JPEG", **kwargs)


def develop_strip(inputs: list[tuple[int, Path]], outdir: Path, prefix: str,
                  opt: DevelopOptions,
                  log: Callable[[str], None] = lambda m: None,
                  numbers: dict[int, int] | None = None) -> list[Path]:
    """Develop raw scans [(frame number, pnm path)] into JPEGs in `outdir`.

    `numbers` maps a strip frame to the number used in the file name (default:
    the frame number itself); rotation is still chosen by strip frame.

    The film base and (by default) the levels come from the whole strip so
    that colours stay consistent from frame to frame.
    """
    if not inputs:
        return []
    outdir.mkdir(parents=True, exist_ok=True)

    # pass 1: sub-sampled copies for the strip statistics (memory friendly)
    small = []
    for _, p in inputs:
        img = load_rotated(p)
        small.append(img[::SUBSAMPLE, ::SUBSAMPLE].copy())
    base = None
    if opt.film != "slide":
        if opt.base is not None:
            base = np.asarray(opt.base, dtype=np.float32) / 65535.0
        else:
            base = imaging.estimate_film_base(small, opt.base_pct, stride=1)
        log("film base (0..1): " + " ".join(f"{b:.4f}" for b in base))

    levels = None
    if opt.levels_scope == "strip":
        levels = imaging.stats_levels(
            [imaging.signal(s, opt.film, base) for s in small], opt.film,
            opt.low_pct, opt.high_pct, stride=1)
        log("levels lo: " + " ".join(f"{v:.3f}" for v in levels.lo)
            + "  hi: " + " ".join(f"{v:.3f}" for v in levels.hi))
    del small

    params = imaging.DevelopParams(
        film=opt.film, base=base, levels=levels, low_pct=opt.low_pct,
        high_pct=opt.high_pct, target_mid=opt.target_mid,
        auto_tone=opt.auto_tone)

    # pass 2: develop each frame
    written = []
    for n, p in inputs:
        img = load_rotated(p)
        turns = frame_turns(n, opt)
        if turns:
            img = imaging.rotate(img, turns)
        if opt.frame_flip.get(n, opt.flip):
            img = np.ascontiguousarray(img[:, ::-1])
        num = (numbers or {}).get(n, n)
        x = imaging.develop_float(img, params)
        rgb = imaging.to_uint8(x)
        grey = opt.film == "bw-neg"
        if opt.tiff16:
            write_tiff16(outdir / f"{prefix}_{num:02d}.tif", imaging.to_uint16(x),
                         opt.dpi, grey, _srgb_icc())
        out = outdir / f"{prefix}_{num:02d}.jpg"
        save_jpeg(rgb, out, opt.quality, opt.dpi, grey=grey)
        log(f"frame {n}: {out}")
        written.append(out)
    return written
