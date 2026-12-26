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
# (reduction factor, median window): dust of ~10..40 px at full size is found on reduced copies
DUST_PASSES = [(12, 7), (6, 5), (3, 5)]
PREVIEW_STEP = 6    # the GUI preview works on a copy sub-sampled by this factor


@dataclass
class Adjust:
    """Per-frame manual corrections (all neutral at 0)."""
    exposure: float = 0.0      # EV, added to the global exposure
    brightness: float = 0.0    # -1..1
    contrast: float = 0.0      # -1..1
    warmth: float = 0.0        # -1 (blue) .. 1 (orange)
    tint: float = 0.0          # -1 (magenta) .. 1 (green)
    headroom: float | None = None   # None: the global value
    dust: float | None = None       # dust/scratch removal 0..1, None: the global value
    crop_l: float = 0.0             # crop fractions 0..0.45 of the finished (rotated) picture
    crop_t: float = 0.0
    crop_r: float = 0.0
    crop_b: float = 0.0

    def neutral(self) -> bool:
        return self == Adjust()


@dataclass
class DevelopOptions:
    film: str = "color-neg"
    extra_rotation: int = 0                      # degrees cw, after the fixed 90
    frame_rotation: dict[int, int] = field(default_factory=dict)
    flip: bool = False                           # mirror left-right, after rotating
    frame_flip: dict[int, bool] = field(default_factory=dict)  # per frame, overrides flip
    base: tuple[float, float, float] | None = None  # raw 16-bit values
    base_pct: float = 99.0
    levels_scope: str = "frame"                  # "frame" (default) or "strip"
    headroom: float = 0.10                       # extra range above the white level (no clipping)
    exposure: float = 0.0                        # EV, applied last
    dust: float = 0.0                            # dust/scratch removal strength 0..1 (0 = off)
    margin: float = 0.08                         # border ignored for the statistics
    frame_adjust: dict[int, Adjust] = field(default_factory=dict)
    low_pct: float = 0.5
    high_pct: float = 99.5
    target_mid: float = 0.45
    auto_tone: bool | None = None   # None: on for negatives, off for slides
    quality: int = 95
    tiff16: bool = False                         # also write 16 bit TIFFs
    dpi: int = 2820


def apply_adjust(x: np.ndarray, ev: float, a: Adjust | None) -> np.ndarray:
    """Exposure (EV), brightness, contrast, warmth and tint on a float 0..1 image."""
    a = a or Adjust()
    ev += a.exposure
    if not (ev or a.brightness or a.contrast or a.warmth or a.tint):
        return x
    x = x * (2.0 ** ev)
    if a.brightness:
        x = x + a.brightness * 0.5
    if a.contrast:
        x = (x - 0.5) * (1.0 + a.contrast) + 0.5
    if a.warmth or a.tint:
        gain = np.array([1 + 0.3 * a.warmth, 1 + 0.3 * a.tint, 1 - 0.3 * a.warmth],
                        dtype=np.float32)
        x = x * gain.reshape(1, 1, 3)
    return np.clip(x, 0.0, 1.0)


def _stats_crop(img: np.ndarray, opt: "DevelopOptions", step: int) -> np.ndarray:
    s = img[::step, ::step]
    my, mx = int(s.shape[0] * opt.margin), int(s.shape[1] * opt.margin)
    return s[my:s.shape[0] - my, mx:s.shape[1] - mx]


def _frame_params(group, opt, n):
    """film base + levels (with headroom) from one frame's statistics crop."""
    base = None
    if opt.film != "slide":
        base = (np.asarray(opt.base, dtype=np.float32) / 65535.0 if opt.base is not None
                else imaging.estimate_film_base(group, opt.base_pct, stride=1))
    adj = opt.frame_adjust.get(n)
    head = adj.headroom if adj and adj.headroom is not None else opt.headroom
    lv = imaging.stats_levels([imaging.signal(s, opt.film, base) for s in group], opt.film,
                              opt.low_pct, opt.high_pct, stride=1)
    lv = imaging.Levels(lv.lo, lv.hi + head * (lv.hi - lv.lo))
    return imaging.DevelopParams(film=opt.film, base=base, levels=lv, low_pct=opt.low_pct,
                                 high_pct=opt.high_pct, target_mid=opt.target_mid,
                                 auto_tone=opt.auto_tone)


def apply_crop(x: np.ndarray, a: Adjust | None) -> np.ndarray:
    if a is None or not (a.crop_l or a.crop_t or a.crop_r or a.crop_b):
        return x
    h, w = x.shape[:2]
    l, r = int(w * a.crop_l), int(w * a.crop_r)
    t, b = int(h * a.crop_t), int(h * a.crop_b)
    if w - l - r < 16 or h - t - b < 16:
        return x
    return np.ascontiguousarray(x[t:h - b, l:w - r])


def dust_passes(strength: float, x: np.ndarray, step: int = 1) -> np.ndarray:
    """Run the dust passes; `step` is the reduction of `x` against the full-size picture
    (the preview: PREVIEW_STEP) so that both find the same specks."""
    for scale, size in DUST_PASSES:
        s = scale // step
        if s >= 1:
            x = imaging.remove_dust(x, strength, size=size, scale=s)
    return x


def _dust(opt: "DevelopOptions", n: int) -> float:
    a = opt.frame_adjust.get(n)
    return a.dust if a and a.dust is not None else opt.dust


def develop_preview(img: np.ndarray, n: int, opt: "DevelopOptions") -> np.ndarray:
    """Fast uint8 development of an already rotated (fixed 90) and sub-sampled
    raw frame, for live previews: per-frame statistics, rotation, flip, adjustments."""
    params = _frame_params([_stats_crop(img, opt, 1)], opt, n)
    turns = frame_turns(n, opt)
    if turns:
        img = imaging.rotate(img, turns)
    if opt.frame_flip.get(n, opt.flip):
        img = np.ascontiguousarray(img[:, ::-1])
    x = apply_adjust(imaging.develop_float(img, params), opt.exposure, opt.frame_adjust.get(n))
    x = dust_passes(_dust(opt, n), x, PREVIEW_STEP)
    return imaging.to_uint8(apply_crop(x, opt.frame_adjust.get(n)))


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
        s = img[::SUBSAMPLE, ::SUBSAMPLE]
        # the frame border (film rebate, holder edge) must not decide the levels
        my, mx = int(s.shape[0] * opt.margin), int(s.shape[1] * opt.margin)
        small.append(s[my:s.shape[0] - my, mx:s.shape[1] - mx].copy())

    def find_base(group):
        if opt.film == "slide":
            return None
        if opt.base is not None:
            return np.asarray(opt.base, dtype=np.float32) / 65535.0
        return imaging.estimate_film_base(group, opt.base_pct, stride=1)

    def find_levels(group, base):
        lv = imaging.stats_levels([imaging.signal(s, opt.film, base) for s in group],
                                  opt.film, opt.low_pct, opt.high_pct, stride=1)
        # headroom: keep the brightest highlights below white instead of clipping them
        return imaging.Levels(lv.lo, lv.hi + opt.headroom * (lv.hi - lv.lo))

    params_for: list[imaging.DevelopParams] = []
    if opt.levels_scope == "strip":
        sbase = find_base(small)
        slevels = find_levels(small, sbase)
        if sbase is not None:
            log("film base (0..1): " + " ".join(f"{b:.4f}" for b in sbase))
        log("levels lo: " + " ".join(f"{v:.3f}" for v in slevels.lo)
            + "  hi: " + " ".join(f"{v:.3f}" for v in slevels.hi))
    for i in range(len(inputs)):
        if opt.levels_scope == "strip":
            b, lv = sbase, slevels
        else:
            pr = _frame_params([small[i]], opt, inputs[i][0])
            params_for.append(pr)
            log(f"frame {inputs[i][0]}: film base "
                + (" ".join(f"{v:.3f}" for v in pr.base) if pr.base is not None else "-")
                + "  levels hi: " + " ".join(f"{v:.3f}" for v in pr.levels.hi))
            continue
        params_for.append(imaging.DevelopParams(
            film=opt.film, base=b, levels=lv, low_pct=opt.low_pct,
            high_pct=opt.high_pct, target_mid=opt.target_mid,
            auto_tone=opt.auto_tone))
    del small

    # pass 2: develop each frame
    written = []
    for (n, p), params in zip(inputs, params_for):
        img = load_rotated(p)
        turns = frame_turns(n, opt)
        if turns:
            img = imaging.rotate(img, turns)
        if opt.frame_flip.get(n, opt.flip):
            img = np.ascontiguousarray(img[:, ::-1])
        num = (numbers or {}).get(n, n)
        x = imaging.develop_float(img, params)
        x = apply_adjust(x, opt.exposure, opt.frame_adjust.get(n))
        x = dust_passes(_dust(opt, n), x)
        x = apply_crop(x, opt.frame_adjust.get(n))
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
