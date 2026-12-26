"""GUI-independent scan session: acquire raw frames, preview, rotate, save.

Everything here is a thin layer over the CLI code (argument parsing,
`run_scan`, `develop_strip`), so the GUI and the command line cannot drift
apart. It does not import Tk and is unit-tested without a display.
"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Callable

from .cli import build_parser, develop_options, run_scan, write_quick
from .numbering import assign_numbers, park_orphan_raws
from .pipeline import Adjust, DevelopOptions, develop_preview, develop_strip, load_rotated

Log = Callable[[str], None]
PREVIEW_QUALITY = 80


def parse_scan_args(outdir: Path, extra: list[str]):
    """Parse GUI choices through the CLI parser (same defaults and checks)."""
    return build_parser().parse_args(["scan", str(outdir), *extra])


class RawMissing(ValueError):
    """The raw scan a picture is developed from is gone (message is meant for the user)."""


class Session:
    """Raw scans of one strip plus the per-frame rotation chosen by the user."""

    def __init__(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="filmscan-gui-"))
        self.inputs: list[tuple[int, Path]] = []
        self.rotation: dict[int, int] = {}      # frame -> extra degrees cw
        self.flipped: set[int] = set()          # frames whose mirroring is toggled
        self.args = None
        self.adjust: dict[int, Adjust] = {}
        self._small: dict = {}
        self.problems: list[str] = []
        self.unscanned: list[int] = []
        self.previews: dict[int, Path] = {}
        # set when the raw scans are written straight into the output folder
        self.raw_outdir: Path | None = None
        self.numbers: dict[int, int] | None = None   # frame -> output number

    # -- acquiring -------------------------------------------------------
    def acquire(self, extra: list[str], log: Log = lambda m: None,
                cancelled: Callable[[], bool] = lambda: False,
                outdir: Path | None = None,
                on_preview: Callable[[int], None] | None = None) -> None:
        """Scan (or, with --from-pnm in `extra`, load) the raw frames.

        With `outdir`, every scanned frame is written to `outdir/raw/` right
        away (<prefix>_<nn>.pnm), so nothing is lost if a later frame fails or
        the program ends; the numbers are fixed now and reused by save().

        `on_preview(n)` is called after each scanned frame once a quick
        preview of it (levels from that frame alone) is in `self.previews`;
        the strip-consistent preview() replaces them when the run is over."""
        args = parse_scan_args(self._tmp / "unused", extra)
        self.args = args
        shutil.rmtree(self._tmp / "kept", ignore_errors=True)
        self.raw_outdir = None
        self.problems = []
        self.unscanned = []
        self.numbers = None
        self.rotation = {}
        self.flipped = set()
        self.adjust = {}
        self._small = {}
        self.previews = {}
        if args.from_pnm:
            missing = [p for p in args.from_pnm if not p.is_file()]
            if missing:
                raise ValueError("not found: " + ", ".join(map(str, missing)))
            self.inputs = list(enumerate(args.from_pnm, start=1))
            return
        if outdir is not None:
            outdir = Path(outdir).expanduser()
            self.numbers = assign_numbers(args.frames, outdir, args.name, args.start,
                                          args.overwrite, args.replace)
            rawdir = outdir / "raw"
            rawdir.mkdir(parents=True, exist_ok=True)
            for f in park_orphan_raws(outdir, args.name, self.numbers):
                log(f"note: a raw scan without pictures was in the way, renamed to {f.name}")
            log("file numbers: " + ", ".join(f"frame {k} -> {v:02d}"
                                             for k, v in self.numbers.items()))
            self.raw_outdir = outdir
        else:
            rawdir = self._tmp / "raw"
            shutil.rmtree(rawdir, ignore_errors=True)
            rawdir.mkdir()
        self.inputs = []

        def frame_done(n: int, path: Path) -> None:
            self.inputs.append((n, path))
            if self.raw_outdir is not None and self.numbers is not None:
                try:    # progressive result: JPEG right away (Save re-develops the strip)
                    write_quick(self._options(None), n, path,
                                self.raw_outdir, args.name, self.numbers, log)
                except Exception as exc:
                    log(f"frame {n}: JPEG failed: {exc}")
            try:
                self.previews[n] = self.preview_frame(n, path)
            except Exception as exc:   # a preview problem must not stop the scan
                log(f"frame {n}: preview failed: {exc}")
                return
            if on_preview:
                on_preview(n)

        self.inputs = run_scan(args, rawdir, log, cancelled, self.numbers, frame_done,
                               self.problems, self.unscanned)
        if not self.inputs:
            raise ValueError("no frame could be scanned")

    def set_options(self, extra: list[str]) -> None:
        """Change development options (film, quality, TIFF, keep-raw...) of
        the already acquired frames; rotations are kept."""
        self.args = parse_scan_args(self._tmp / "unused", extra)

    # -- developing ------------------------------------------------------
    def _options(self, quality: int | None, tiff16: bool | None = None) -> DevelopOptions:
        opt = develop_options(self.args)
        opt.frame_rotation = {**opt.frame_rotation, **{
            n: (opt.frame_rotation.get(n, opt.extra_rotation) + d) % 360
            for n, d in self.rotation.items()}}
        # effective mirroring: --flip, xor --flip-frame N, xor the GUI toggle
        cli_toggled = set(opt.frame_flip)
        opt.frame_flip = {n: opt.flip ^ (n in cli_toggled) ^ (n in self.flipped)
                          for n, _ in self.inputs}
        opt.frame_adjust = {n: a for n, a in self.adjust.items() if not a.neutral()}
        if quality is not None:
            opt.quality = quality
        if tiff16 is not None:
            opt.tiff16 = tiff16
        return opt

    def preview(self, log: Log = lambda m: None) -> dict[int, Path]:
        """Develop all frames into a temporary folder; returns frame -> JPEG."""
        pdir = self._tmp / "preview"
        shutil.rmtree(pdir, ignore_errors=True)
        files = develop_strip(self.inputs, pdir, "preview",
                              self._options(PREVIEW_QUALITY, tiff16=False), log)
        self.previews = {n: f for (n, _), f in zip(self.inputs, files)}
        return self.previews

    def preview_frame(self, n: int, path: Path) -> Path:
        """Quick preview of a single frame (its own levels and film base)."""
        pdir = self._tmp / "preview_live"
        pdir.mkdir(exist_ok=True)
        opt = self._options(PREVIEW_QUALITY, tiff16=False)
        opt.levels_scope = "frame"
        (f,) = develop_strip([(n, path)], pdir, "live", opt, lambda m: None, {n: n})
        return f

    # -- manual adjustments ------------------------------------------------
    def get_adjust(self, frame: int) -> Adjust:
        return self.adjust.get(frame, Adjust())

    def set_adjust(self, frame: int, adj: Adjust) -> None:
        if frame not in dict(self.inputs):
            raise ValueError("bad frame")
        self.adjust[frame] = adj

    def adjusted_preview(self, frame: int):
        """uint8 RGB array of the frame with its current adjustments, developed
        from a cached sub-sampled copy of the raw scan (fast enough for sliders)."""
        if frame not in self._small:
            path = self._raw_path(frame)
            self._small[frame] = load_rotated(path)[::6, ::6].copy()
        return develop_preview(self._small[frame], frame, self._options(None, tiff16=False))

    def _raw_path(self, frame: int) -> Path:
        """The raw scan of `frame`; RawMissing (a plain message) when it is gone."""
        path = dict(self.inputs).get(frame)
        if path is None or not Path(path).is_file():
            raise RawMissing(f"The raw scan of frame {frame} is no longer available"
                             + (f" ({path})" if path else "") + ". Scan it again or open the raw PNM file.")
        return Path(path)

    def render_full(self, frame: int) -> Path:
        """Full-size JPEG of one frame as it would be saved now (all corrections),
        for the full-screen viewer."""
        path = self._raw_path(frame)
        vdir = self._tmp / "view"
        vdir.mkdir(exist_ok=True)
        opt = self._options(92, tiff16=False)
        (f,) = develop_strip([(frame, path)], vdir, "view", opt, lambda m: None, {frame: frame})
        return f

    def rotate(self, frame: int, degrees: int) -> None:
        if degrees % 90 or frame not in dict(self.inputs):
            raise ValueError("bad rotation or frame")
        self.rotation[frame] = (self.rotation.get(frame, 0) + degrees) % 360

    def flip(self, frame: int) -> None:
        """Mirror (or un-mirror) one frame left-right."""
        if frame not in dict(self.inputs):
            raise ValueError("bad frame")
        self.flipped ^= {frame}

    # -- saving ----------------------------------------------------------
    def save(self, outdir: Path, name: str | None = None,
             log: Log = lambda m: None) -> list[Path]:
        """Final develop with the chosen quality/TIFF/rotation into `outdir`."""
        prefix = name or self.args.name
        outdir = Path(outdir)
        autosaved = (self.raw_outdir is not None and self.numbers is not None
                     and outdir.resolve() == self.raw_outdir.resolve()
                     and prefix == self.args.name)
        if autosaved:   # numbers fixed at scan time, raws already in outdir/raw
            numbers = {n: self.numbers[n] for n, _ in self.inputs}
        else:
            numbers = assign_numbers([n for n, _ in self.inputs], outdir, prefix,
                                     self.args.start, self.args.overwrite,
                                     getattr(self.args, "replace", False))
        for n, _ in self.inputs:
            self._raw_path(n)       # a missing raw is reported before anything is written
        outdir.mkdir(parents=True, exist_ok=True)
        files = develop_strip(self.inputs, outdir, prefix,
                              self._options(None), log, numbers)
        if autosaved:
            if not self.args.keep_raw:
                # raws were only a safety copy next to the pictures: take them out of the output
                # folder, but keep them for this session (viewer, sliders, a second Save)
                kept = self._tmp / "kept"
                kept.mkdir(exist_ok=True)
                moved = []
                for n, p in self.inputs:
                    if p.exists():
                        dest = kept / p.name
                        shutil.move(str(p), dest)
                        p = dest
                    moved.append((n, p))
                self.inputs = moved
                try:
                    (outdir / "raw").rmdir()
                except OSError:
                    pass
        elif self.args.keep_raw:
            raw = outdir / "raw"
            raw.mkdir(exist_ok=True)
            for n, p in self.inputs:
                shutil.copy2(p, raw / f"{prefix}_{numbers[n]:02d}.pnm")
        return files

    def close(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)
