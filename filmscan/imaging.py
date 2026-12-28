"""Image processing for raw Dual III colour-negative scans.

Everything here works on numpy arrays and needs no scanner. The raw scan
from the scanner is transmission data: bright = much light passed the film.
A colour negative has an orange base (the brightest part of the film, no
image density), so a positive is found per channel from the density
D = -log10(raw / base).

Steps (see docs/pipeline.md):
  rotate 90 deg clockwise -> film base per strip -> density
  -> per channel black/white level (per strip or per frame)
  (film types: color-neg, bw-neg, slide - see `signal`)
  -> mid-tone target -> 8 bit output.

Prototype: the maths is plain and conservative; it is not colour managed.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

EPS = 1e-4  # smallest transmission ratio used (density 4.0)


def to_float(raw: np.ndarray) -> np.ndarray:
    """uint8/uint16 (or float 0..1) -> float32 in 0..1, shape (h, w, 3)."""
    if raw.ndim != 3 or raw.shape[2] != 3:
        raise ValueError("expected a colour image of shape (h, w, 3)")
    if raw.dtype == np.uint16:
        return raw.astype(np.float32) / 65535.0
    if raw.dtype == np.uint8:
        return raw.astype(np.float32) / 255.0
    return raw.astype(np.float32)


def rotate(img: np.ndarray, quarter_turns_cw: int) -> np.ndarray:
    """Rotate by multiples of 90 degrees, clockwise."""
    return np.ascontiguousarray(np.rot90(img, k=-(quarter_turns_cw % 4)))


def estimate_film_base(frames: list[np.ndarray], percentile: float = 99.0,
                       stride: int = 8) -> np.ndarray:
    """Film base per channel (float 0..1) from one strip.

    Pools a sub-sampled copy of all frames and takes a high percentile per
    channel: the base is the brightest film area. If the scan window shows
    no unexposed/thin film the value can be too low; override it with a
    manual base then.
    """
    if not frames:
        raise ValueError("no frames")
    pooled = np.concatenate(
        [f[::stride, ::stride].reshape(-1, 3) for f in frames], axis=0)
    base = np.percentile(pooled, percentile, axis=0).astype(np.float32)
    return np.maximum(base, EPS)


def density(img: np.ndarray, base: np.ndarray) -> np.ndarray:
    """Optical density relative to the film base, >= 0, per channel."""
    ratio = np.clip(img / base.reshape(1, 1, 3), EPS, 1.0)
    return (-np.log10(ratio)).astype(np.float32)


@dataclass(frozen=True)
class Levels:
    lo: np.ndarray  # per channel density that maps to black
    hi: np.ndarray  # per channel density that maps to white


def estimate_levels(dens: list[np.ndarray], low_pct: float = 0.5,
                    high_pct: float = 99.5, stride: int = 8) -> Levels:
    """Per-channel density levels from one or more density images.

    A dense negative area (high density) is a bright scene area, so the
    density itself is already the "bright = large" quantity: `lo` maps to
    black, `hi` to white. No further inversion is needed.
    """
    pooled = np.concatenate(
        [d[::stride, ::stride].reshape(-1, 3) for d in dens], axis=0)
    lo = np.percentile(pooled, low_pct, axis=0).astype(np.float32)
    hi = np.percentile(pooled, high_pct, axis=0).astype(np.float32)
    hi = np.maximum(hi, lo + 1e-3)  # flat image: avoid division by zero
    return Levels(lo, hi)


def apply_levels(dens: np.ndarray, levels: Levels) -> np.ndarray:
    x = (dens - levels.lo.reshape(1, 1, 3)) / (levels.hi - levels.lo).reshape(1, 1, 3)
    return np.clip(x, 0.0, 1.0)


def luma(x: np.ndarray) -> np.ndarray:
    return x[..., 0] * 0.2126 + x[..., 1] * 0.7152 + x[..., 2] * 0.0722


def midtone_gamma(x: np.ndarray, target: float = 0.45, stride: int = 8,
                  limits: tuple[float, float] = (0.5, 2.0)) -> float:
    """Exponent g so that median(luma ** g) == target (clamped)."""
    med = float(np.median(luma(x[::stride, ::stride])))
    med = min(max(med, 1e-3), 0.999)
    g = float(np.log(target) / np.log(med))
    return min(max(g, limits[0]), limits[1])


def to_uint8(x: np.ndarray) -> np.ndarray:
    return np.clip(np.rint(x * 255.0), 0, 255).astype(np.uint8)


def to_uint16(x: np.ndarray) -> np.ndarray:
    return np.clip(np.rint(x * 65535.0), 0, 65535).astype(np.uint16)


FILM_TYPES = ("color-neg", "bw-neg", "slide")


def signal(img: np.ndarray, film: str, base: np.ndarray | None) -> np.ndarray:
    """Per-pixel quantity where larger means brighter in the final picture.

    color-neg: density per channel, relative to the orange film base.
    bw-neg:    mean density of the three channels (no colour), replicated
               to three channels so the rest of the pipeline is shared.
    slide:     the linear transmission itself (a slide is already positive).
    """
    if film == "slide":
        return img
    if base is None:
        raise ValueError(f"film type {film} needs a film base")
    d = density(img, base)
    if film == "color-neg":
        return d
    if film == "bw-neg":
        return np.repeat(d.mean(axis=2, keepdims=True), 3, axis=2)
    raise ValueError(f"unknown film type {film!r}")


def link_levels(lv: Levels) -> Levels:
    """Same black/white for all channels (keeps a slide's colour balance)."""
    return Levels(np.full(3, lv.lo.mean(), dtype=np.float32),
                  np.full(3, lv.hi.mean(), dtype=np.float32))


def stats_levels(sigs: list[np.ndarray], film: str, low_pct: float,
                 high_pct: float, stride: int = 8) -> Levels:
    lv = estimate_levels(sigs, low_pct, high_pct, stride)
    return link_levels(lv) if film == "slide" else lv


@dataclass(frozen=True)
class DevelopParams:
    film: str = "color-neg"
    base: np.ndarray | None = None
    levels: Levels | None = None  # None: levels per frame
    low_pct: float = 0.5
    high_pct: float = 99.5
    target_mid: float = 0.45
    auto_tone: bool | None = None  # None: on for negatives, off for slides


def develop(img: np.ndarray, p: DevelopParams) -> np.ndarray:
    """Like `develop_float`, but uint8 (h, w, 3)."""
    return to_uint8(develop_float(img, p))


def develop_float(img: np.ndarray, p: DevelopParams) -> np.ndarray:
    """float (h, w, 3) raw transmission, already rotated -> float 0..1.

    For bw-neg all three output channels are equal.
    """
    sig = signal(img, p.film, p.base)
    levels = p.levels or stats_levels([sig], p.film, p.low_pct, p.high_pct,
                                      stride=8)
    x = apply_levels(sig, levels)
    if p.film == "slide":
        x = srgb_encode(x)  # transmission is linear light
    auto = p.auto_tone if p.auto_tone is not None else p.film != "slide"
    if auto:
        x = x ** midtone_gamma(x, p.target_mid)
    return x


def remove_dust(x: np.ndarray, strength: float, size: int = 9, scale: int = 1) -> np.ndarray:
    """Replace small bright or dark specks (dust, hairs, scratches) by the local
    median. `x` is a float 0..1 image; `strength` 0..1 sets how faint a speck
    may be (0 = off, 1 = very sensitive); `size` is the median window in pixels
    (specks narrower than about half of it vanish; use 5 for sub-sampled previews).
    Simple and conservative: only pixels that differ strongly from the median are
    touched (plus a 2 px margin), so grain and detail stay."""
    if strength <= 0:
        return x
    from PIL import Image, ImageFilter
    if scale > 1:
        # real dust is tens of pixels wide at full resolution: find and repair it on a
        # reduced copy, then paint the repaired values into the full-size picture
        h, w = x.shape[:2]
        small = np.stack([np.asarray(Image.fromarray(np.ascontiguousarray(x[..., c]), "F")
                                     .reduce(scale)) for c in range(3)], axis=-1)
        fixed = remove_dust(small, strength, size, 1)
        changed = (fixed != small).any(axis=2)
        if not changed.any():
            return x
        grow = np.asarray(Image.fromarray((changed * 255).astype(np.uint8))
                          .filter(ImageFilter.MaxFilter(3)).resize((w, h), Image.NEAREST)) > 0
        up = np.stack([np.asarray(Image.fromarray(np.ascontiguousarray(fixed[..., c]), "F")
                                  .resize((w, h), Image.BICUBIC)) for c in range(3)], axis=-1)
        out = x.copy()
        out[grow] = up[grow]
        return out
    u8 = to_uint8(x)
    luma8 = np.asarray(Image.fromarray(u8).convert("L"))
    thr = 60.0 - 45.0 * min(max(strength, 0.0), 1.0)          # 60 .. 15 of 255
    # cheap pre-selection: where does the picture differ from its blurred self?
    blur = np.asarray(Image.fromarray(luma8).filter(ImageFilter.BoxBlur(size)))
    cand = np.abs(luma8.astype(np.int16) - blur.astype(np.int16)) > thr * 0.6
    if not cand.any():
        return x
    out = x.copy()
    tile, pad = 96, size + 3
    h, w = luma8.shape
    for ty in range(0, h, tile):
        for tx in range(0, w, tile):
            if not cand[ty:ty + tile, tx:tx + tile].any():
                continue
            y0, y1 = max(ty - pad, 0), min(ty + tile + pad, h)
            x0, x1 = max(tx - pad, 0), min(tx + tile + pad, w)
            lum = luma8[y0:y1, x0:x1]
            med_l = np.asarray(Image.fromarray(lum).filter(ImageFilter.MedianFilter(size)))
            mask = np.abs(lum.astype(np.int16) - med_l.astype(np.int16)) > thr
            if not mask.any():
                continue
            mask = np.asarray(Image.fromarray((mask * 255).astype(np.uint8))
                              .filter(ImageFilter.MaxFilter(5))) > 0
            crop = u8[y0:y1, x0:x1]
            med = np.stack([np.asarray(Image.fromarray(np.ascontiguousarray(crop[..., c]))
                                       .filter(ImageFilter.MedianFilter(size)))
                            for c in range(3)], axis=-1).astype(np.float32) / 255.0
            cy, cx = ty - y0, tx - x0
            core = (slice(cy, cy + min(tile, h - ty)), slice(cx, cx + min(tile, w - tx)))
            m = mask[core]
            dst = out[ty:ty + tile, tx:tx + tile]
            dst[m] = med[core][m]
    return out


def srgb_encode(x: np.ndarray) -> np.ndarray:
    return np.where(x <= 0.0031308, 12.92 * x,
                    1.055 * np.power(x, 1 / 2.4) - 0.055).astype(np.float32)


def auto_levels(img: np.ndarray, low_pct: float = 0.5,
                high_pct: float = 99.5) -> np.ndarray:
    """Plain per-channel stretch of an already positive image."""
    f = to_float(img)
    lv = estimate_levels([f], low_pct, high_pct)
    return to_uint8(apply_levels(f, lv))
