"""Command line: `filmscan scan OUTDIR` (scan a strip) or with --from-pnm."""
from __future__ import annotations

import argparse
import dataclasses
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from . import __version__, device
from .numbering import assign_numbers, park_orphan_raws
from .pipeline import DevelopOptions, develop_strip
from .scan import (IO_ERROR, KeepAlive, OPEN_FAILED, holder_state, backend_calibrate, NOT_RESPONDING_HELP, ScanError, ScannerNotResponding,
                   ScanSettings, build_command, detect_device, scan_frame)


# failures worth waiting for: the unit says it is busy / not ready. An I/O error is not
# one of them: the unit does not answer any more and needs a power cycle
RETRYABLE = re.compile(r"busy|not ready", re.I)


def sleep_cancellable(seconds: float, cancelled=lambda: False) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end and not cancelled():
        time.sleep(min(0.1, max(0.0, end - time.monotonic())))


def parse_frames(spec: str) -> list[int]:
    """'6' -> 1..6, '1-4', '1,3,5', '2-3,6'."""
    spec = spec.strip()
    if spec.isdigit():
        n = int(spec)
        return list(range(1, n + 1)) if n > 0 else []
    out: list[int] = []
    for part in spec.split(","):
        a, _, b = part.partition("-")
        try:
            lo, hi = int(a), int(b or a)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"bad frame list {spec!r}") from exc
        if lo < 1 or hi < lo:
            raise argparse.ArgumentTypeError(f"bad frame list {spec!r}")
        out += range(lo, hi + 1)
    return sorted(set(out))


def format_frames(frames: list[int]) -> str:
    """[1, 2, 3, 5] -> '1-3,5' (the inverse of parse_frames)."""
    out, i, fs = [], 0, sorted(frames)
    while i < len(fs):
        j = i
        while j + 1 < len(fs) and fs[j + 1] == fs[j] + 1:
            j += 1
        out.append(str(fs[i]) if i == j else f"{fs[i]}-{fs[j]}")
        i = j + 1
    return ",".join(out)


def parse_rotate_frame(spec: str) -> tuple[int, int]:
    try:
        n, deg = spec.split(":")
        n, deg = int(n), int(deg)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("use FRAME:DEGREES, e.g. 3:180") from exc
    if deg % 90 or n < 1:
        raise argparse.ArgumentTypeError("degrees must be a multiple of 90")
    return n, deg % 360


def parse_base(spec: str) -> tuple[float, float, float]:
    try:
        r, g, b = (float(v) for v in spec.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("use R,G,B raw values, e.g. 52000,41000,22000") from exc
    return r, g, b


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="filmscan",
        description="Scan a film strip (colour/B&W negative or slide) with the Minolta Dimage "
                    "Scan Dual III (SANE) and write positive JPEGs.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="scan a strip (or process --from-pnm files)")
    s.add_argument("outdir", type=Path, help="output directory for the JPEGs")
    s.add_argument("--name", "--prefix", dest="name", default="strip",
                   help="file name prefix: <prefix>_<nn>.jpg (default: strip)")
    s.add_argument("--start", type=int, metavar="N", default=None,
                   help="number of the first frame in the file names; default: "
                        "continue after the highest existing <prefix>_<nn> in "
                        "OUTDIR (1 for an empty folder)")
    s.add_argument("--replace", action="store_true",
                   help="re-scan: frame N replaces picture <prefix>_<N> (e.g. --frames 3 "
                        "--replace redoes picture 3); without it new pictures get the "
                        "next free numbers and nothing is overwritten")
    s.add_argument("--overwrite", action="store_true",
                   help="allow replacing existing files (never silent otherwise)")

    g = s.add_argument_group("scanning (needs the scanner)")
    g.add_argument("--frames", default="6", type=parse_frames,
                   help="N, or a list like 1-4 or 2,3,6 (default 6)")
    g.add_argument("--device", default=os.environ.get("FILMSCAN_DEVICE"),
                   help="SANE device name (default: $FILMSCAN_DEVICE, else detected "
                        "with `scanimage -L`: the Minolta, else the first avision device)")
    g.add_argument("--resolution", type=int, default=2820)
    g.add_argument("--depth", choices=["auto", "16", "8"], default="16",
                   help="16: --mode '16bit Color' (default); 8: --mode Color; "
                        "auto: 16 bit, 8 bit if the mode is refused")
    g.add_argument("--autofocus", action=argparse.BooleanOptionalAction, default=True,
                   help="pass --autofocus=yes to the backend (default on; "
                        "--no-autofocus for the plain scan without focusing)")
    g.add_argument("--autofocus-each-frame", action=argparse.BooleanOptionalAction, default=False,
                   help="run the autofocus for every frame; default: once, on the first "
                        "scanned frame, and the value it found is reused as --focus "
                        "for the other frames (fewer aborts, faster)")
    g.add_argument("--focus", type=int, metavar="N",
                   help="fixed focus value (--focus N of the backend); turns the autofocus off")
    g.add_argument("--soft-init", action="store_true",
                   help="EXPERIMENT: SANE_AVISION_DUAL3_SOFT_INIT=1, the backend sends SEND 0x92 "
                        "(init) before every frame; each frame's log line says it was on")
    g.add_argument("--pause", type=float, default=10.0, metavar="S",
                   help="seconds to wait between frames (default 10)")
    g.add_argument("--retries", type=int, default=4, metavar="N",
                   help="retries of a frame that fails because the scanner is busy "
                        "(open/I-O error); waits retry-wait, 2x, 4x ... (default 4)")
    g.add_argument("--retry-wait", type=float, default=5.0, metavar="S",
                   help="first wait before a retry (default 5 s)")
    g.add_argument("--no-holder-check", action="store_true",
                   help="do not look for the film holder (a plain open) before the first scan")
    g.add_argument("--calibrate", action="store_true",
                   help="do the proven start sequence first: asks you to take the film holder "
                        "OUT, calibrates/initialises the unit (scanimage --help), asks you to "
                        "insert the holder, waits --settle seconds. Needed once after every "
                        "power-on, otherwise scans fail with I/O errors")
    g.add_argument("--settle", type=float, default=20.0, metavar="S",
                   help="seconds to wait after inserting the holder (default 20)")
    g.add_argument("--timeout", type=float, default=900.0, help="seconds per frame")
    g.add_argument("--scanimage", default=os.environ.get("FILMSCAN_SCANIMAGE", "scanimage"),
                   help="path of scanimage (default: $FILMSCAN_SCANIMAGE, else scanimage)")
    g.add_argument("--keep-raw", action="store_true",
                   help="keep the raw PNM scans in OUTDIR/raw")
    g.add_argument("--dry-run", action="store_true",
                   help="only print the scanimage commands")
    g.add_argument("--from-pnm", nargs="+", type=Path, metavar="FILE",
                   help="do not scan: develop these raw scanner PNM files "
                        "(numbered 1.. in the given order)")

    d = s.add_argument_group("development")
    d.add_argument("--film", choices=["color-neg", "bw-neg", "slide"], default="color-neg",
                   help="color-neg: colour negative (default); bw-neg: black "
                        "and white negative (grey JPEG); slide: positive "
                        "transparency (no inversion, no film base)")
    d.add_argument("--rotate", type=int, default=180, choices=[0, 90, 180, 270],
                   help="extra clockwise rotation of all frames, after the fixed 90 "
                        "(default 180: the strip comes out of the scanner upside down)")
    d.add_argument("--rotate-frame", action="append", type=parse_rotate_frame,
                   default=[], metavar="N:DEG",
                   help="extra rotation of frame N, e.g. 3:180 (repeatable)")
    d.add_argument("--flip", action=argparse.BooleanOptionalAction, default=False,
                   help="mirror all frames left-right (after rotating); on by "
                        "default because the holder lies emulsion side down on "
                        "this scanner, --no-flip turns it off")
    d.add_argument("--flip-frame", action="append", type=int, default=[], metavar="N",
                   help="toggle the mirroring of frame N (repeatable)")
    d.add_argument("--base", type=parse_base, metavar="R,G,B",
                   help="film base as raw 16 bit values instead of estimating it "
                        "(negatives only)")
    d.add_argument("--base-percentile", type=float, default=99.0)
    d.add_argument("--levels", choices=["strip", "frame"], default="frame",
                   help="black/white levels and film base per frame (default; every frame "
                        "is finished right after its scan) or from the whole strip "
                        "(consistent colours, developed at the end)")
    d.add_argument("--headroom", type=float, default=0.10, metavar="F",
                   help="extra range above the white level so highlights are not "
                        "blown out (default 0.10; 0 = old behaviour)")
    d.add_argument("--dust", type=float, default=0.0, metavar="S",
                   help="remove dust, hairs and small scratches: strength 0..1 "
                        "(default 0 = off; try 0.5). Replaces small specks by the local "
                        "median; very fine picture detail can suffer at high values")
    d.add_argument("--exposure", type=float, default=0.0, metavar="EV",
                   help="brightness correction in stops, e.g. -0.5 (default 0)")
    d.add_argument("--black-percentile", type=float, default=0.5)
    d.add_argument("--white-percentile", type=float, default=99.5)
    d.add_argument("--target-mid", type=float, default=0.45,
                   help="mid-tone target 0..1 (default 0.45)")
    tone = d.add_mutually_exclusive_group()
    tone.add_argument("--no-auto-tone", action="store_true",
                      help="no mid-tone adjustment (default for slides is off, "
                           "for negatives on)")
    tone.add_argument("--auto-tone", action="store_true",
                      help="force the mid-tone adjustment (e.g. for slides)")
    d.add_argument("--quality", type=int, default=95, choices=range(1, 101),
                   metavar="1-100", help="JPEG quality (default 95)")
    d.add_argument("--tiff16", action="store_true",
                   help="also write an uncompressed 16 bit TIFF per frame "
                        "(<name>_<nn>.tif; 16 bit grey for bw-neg)")

    f = sub.add_parser("firmware", help="load the vendor firmware into the scanner after power-on",
                       description="The Dual III has no firmware after power-on and reports "
                                   "'cover open' (80/02) until it is uploaded. Takes about "
                                   "30 s. Needs libusb-1.0 headers and a C compiler (the USB "
                                   "helper is built on first use) and access to the USB device.")
    f.add_argument("path", type=Path, help="DS_Dual3.BIN, a vendor file containing it, or a "
                                           "directory of the Minolta software")
    f.add_argument("--force", action="store_true",
                   help="upload even if the scanner does not ask for a firmware")
    f.add_argument("--save", type=Path, metavar="FILE",
                   help="also keep the extracted, unmodified image")
    c = sub.add_parser("calibrate", help="read the scanner's dark/white calibration data",
                       description="Read-only diagnostic: reads the dark and white calibration "
                                   "data of the empty scanner and prints statistics. Remove the "
                                   "film holder first. Nothing is stored in the scanner.")
    c.add_argument("--save", metavar="PREFIX",
                   help="write PREFIX-dark.raw and PREFIX-white.raw")
    return p


def last_line(msg: str) -> str:
    lines = [l for l in msg.strip().splitlines() if l.strip()]
    return lines[-1] if lines else msg


def run_scan(args: argparse.Namespace, rawdir: Path,
             log=lambda m: print(m, file=sys.stderr),
             cancelled=lambda: False,
             numbers: dict[int, int] | None = None,
             on_frame=None, problems: list[str] | None = None,
             unscanned: list[int] | None = None) -> list[tuple[int, Path]]:
    """Scan the frames of `args`. `on_frame(n, path)` is called right after
    each successfully scanned frame (the GUI shows it at once)."""
    device = args.device
    if device is None and not args.dry_run:
        try:
            device = detect_device(args.scanimage, log=log)
        except ScanError as exc:
            log(f"scanner detection failed: {exc}")
        else:
            log(f"scanner: {device}" if device else
                "no avision scanner listed by scanimage -L: using scanimage's default "
                "(is it switched on, and the firmware loaded?)")
    autofocus = args.autofocus and args.focus is None
    if args.focus is not None and args.autofocus and not args.dry_run:
        log(f"fixed focus {args.focus}: autofocus is off")
    settings = ScanSettings(device, args.resolution, args.depth,
                            autofocus, args.timeout,
                            args.scanimage, args.focus, args.soft_init)
    if (not args.dry_run and device and not args.no_holder_check
            and not os.environ.get("FILMSCAN_NO_HOLDER_CHECK")):
        # a scan without a holder hangs the unit (power cycle needed): look first
        log("checking that a film holder is in the scanner (plain open) ...")
        state = holder_state(args.scanimage, device, log, cancelled)
        if state is False:
            raise ScanError("No film holder detected in the scanner: nothing was scanned. "
                            "Insert the holder with the strip and start again.")
        log("film holder detected" if state else "holder check: unknown, continuing")
    got: list[tuple[int, Path]] = []
    first = True
    for n in args.frames:
        if cancelled():
            log("cancelled")
            break
        out = rawdir / f"{args.name}_{(numbers or {}).get(n, n):02d}.pnm"
        if args.dry_run:
            depth = 8 if args.depth == "8" else 16
            print(" ".join(build_command(settings, n, depth)), f"> {out}")
            continue
        if not first and args.pause > 0:
            log(f"waiting {args.pause:g} s for the scanner to settle")
            with KeepAlive(args.scanimage, settings.device):
                sleep_cancellable(args.pause, cancelled)
        first = False
        log(f"frame {n}: scanning (can take a minute or two)")
        depth = None
        attempt = 0
        redetected = False
        while True:
            try:
                info: dict = {}
                depth = scan_frame(settings, n, out, log, cancelled, info)
                if (settings.autofocus and not args.autofocus_each_frame
                        and info.get("focus") is not None):
                    log(f"autofocus chose focus {info['focus']}: reusing it for the "
                        "remaining frames (--autofocus-each-frame to focus every frame)")
                    settings = dataclasses.replace(settings, autofocus=False,
                                                   focus=info["focus"])
                break
            except ScanError as exc:
                msg = str(exc)
                dead = bool(IO_ERROR.search(msg) or OPEN_FAILED.search(msg)
                            or "scanner not responding" in msg.lower())
                if dead and OPEN_FAILED.search(msg) and args.device is None and not redetected:
                    # the device name may just be stale (new USB number): look once,
                    # but never retry a name that is still the same
                    redetected = True
                    try:
                        dev = detect_device(args.scanimage, refresh=True, log=log)
                    except ScanError:
                        dev = None
                    if dev and dev != settings.device:
                        log(f"scanner: {dev}")
                        settings = dataclasses.replace(settings, device=dev)
                        continue
                if dead:
                    # the unit does not answer: every further attempt only
                    # prolongs the hang, so the whole strip stops here
                    log(f"frame {n}: {msg}")
                    log(NOT_RESPONDING_HELP)
                    left = [f for f in args.frames if f not in {g for g, _ in got}]
                    if unscanned is not None:
                        unscanned[:] = left
                    if problems is not None:
                        problems.append(f"Frame {n} failed, the strip was stopped: "
                                        f"{last_line(msg)}\n\n{NOT_RESPONDING_HELP}\n"
                                        f"Frames still to scan: {format_frames(left)} "
                                        "(the finished frames are kept; numbering continues)")
                    log(f"frames still to scan: {format_frames(left)}")
                    if not got:
                        raise ScannerNotResponding(NOT_RESPONDING_HELP) from exc
                    return got           # keep what is already scanned
                if attempt >= args.retries or not RETRYABLE.search(msg) or cancelled():
                    log(f"frame {n}: FAILED, skipped: {exc}")
                    if problems is not None:
                        problems.append(f"Frame {n} failed and was skipped: {last_line(msg)}")
                    break
                wait = args.retry_wait * 2 ** attempt
                log(f"frame {n}: scanner busy ({exc}); waiting {wait:g} s, "
                    f"retry {attempt + 1}/{args.retries}")
                with KeepAlive(args.scanimage, settings.device):
                    sleep_cancellable(wait, cancelled)
                attempt += 1
        if depth is None:
            continue
        log(f"frame {n}: ok ({depth} bit), raw scan: {out}")
        got.append((n, out))
        if on_frame:
            with KeepAlive(args.scanimage, settings.device):   # the preview can take a while
                on_frame(n, out)
    if unscanned is not None and not args.dry_run:
        unscanned[:] = [f for f in args.frames if f not in {g for g, _ in got}]
    return got


def start_sequence(args: argparse.Namespace, log, ask=None) -> None:
    """The sequence that is proven on the hardware: calibrate with an EMPTY holder,
    then insert the holder and wait."""
    ask = ask or input
    ask("Take the film holder OUT of the scanner, then press Enter ... ")
    device = args.device or detect_device(args.scanimage, refresh=True, log=log)
    log(f"scanner: {device or 'default device'}")
    backend_calibrate(args.scanimage, device, log=log)
    log("calibration: OK")
    for attempt in range(1, 6):
        ask("Insert the film holder with the strip now, THEN press Enter ... ")
        if args.no_holder_check:
            break
        state = holder_state(args.scanimage, device, log)
        if state is not False:
            log("film holder detected" if state else "holder check: unknown, continuing")
            break
        log("No film holder detected: insert it and confirm again")
    else:
        raise ScanError("no film holder detected after 5 attempts")
    # From here (holder in: a ping is a short open, not a 10 s calibration) until the scan
    # starts the unit must not fall asleep.
    with KeepAlive(args.scanimage, device, log=log):
        log(f"waiting {args.settle:g} s for the unit to settle")
        sleep_cancellable(args.settle)


def write_quick(opt: DevelopOptions, n: int, path: Path, outdir: Path, prefix: str,
                numbers: dict[int, int], log) -> list[Path]:
    """Develop one frame right after it was scanned (levels from that frame alone).
    With --levels strip this is only a quick version that the strip develop at the
    end overwrites; with --levels frame (default) it is the final result."""
    final = opt.levels_scope == "frame"
    q = dataclasses.replace(opt, levels_scope="frame", tiff16=opt.tiff16 and final)
    return develop_strip([(n, path)], outdir, prefix, q, log, {n: numbers[n]})


def develop_options(args: argparse.Namespace) -> DevelopOptions:
    """DevelopOptions from parsed `scan` arguments (shared with the GUI)."""
    return DevelopOptions(
        extra_rotation=args.rotate, frame_rotation=dict(args.rotate_frame),
        flip=args.flip, frame_flip={n: not args.flip for n in args.flip_frame},
        base=args.base, base_pct=args.base_percentile, levels_scope=args.levels,
        low_pct=args.black_percentile, high_pct=args.white_percentile,
        target_mid=args.target_mid, headroom=args.headroom, exposure=args.exposure, dust=args.dust, auto_tone=(False if args.no_auto_tone else True if args.auto_tone else None),
        film=args.film,
        quality=args.quality, tiff16=args.tiff16, dpi=args.resolution)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    log = lambda m: print(m, file=sys.stderr)  # noqa: E731
    if args.cmd in ("firmware", "calibrate"):
        try:
            if args.cmd == "firmware":
                device.upload_firmware(args.path, log, args.force, args.save)
            else:
                device.read_calibration(log, args.save)
        except (device.DeviceError, OSError) as exc:
            log(f"error: {exc}")
            return 1
        return 0
    opt = develop_options(args)
    log(f"filmscan {__version__}: scan "
        + (f"{len(args.from_pnm)} PNM file(s)" if args.from_pnm else f"frame(s) {args.frames}")
        + f" -> {args.outdir}")

    args.outdir.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        planned = (list(range(1, len(args.from_pnm) + 1)) if args.from_pnm
                   else args.frames)
        numbers = assign_numbers(planned, args.outdir, args.name, args.start,
                                 args.overwrite, args.replace)
        if not args.from_pnm and args.keep_raw:
            for f in park_orphan_raws(args.outdir, args.name, numbers):
                log(f"note: a raw scan without pictures was in the way, renamed to {f.name}")
        log("file numbers: " + ", ".join(f"frame {k} -> {v:02d}" for k, v in numbers.items()))
        if args.from_pnm:
            missing = [p for p in args.from_pnm if not p.is_file()]
            if missing:
                log(f"error: not found: {', '.join(map(str, missing))}")
                return 2
            inputs = list(enumerate(args.from_pnm, start=1))
        else:
            if args.calibrate and not args.dry_run:
                start_sequence(args, log)
            elif not args.dry_run:
                log("note: once after every power-on the unit must be calibrated with an EMPTY "
                    "holder (use --calibrate), otherwise the scan fails with I/O errors")
            if args.keep_raw:
                rawdir = args.outdir / "raw"
                rawdir.mkdir(exist_ok=True)
            else:
                tmp = tempfile.mkdtemp(prefix="filmscan-")
                rawdir = Path(tmp)
            written: list[Path] = []

            def quick(n: int, path: Path) -> None:
                try:    # progressive result: JPEG right after each frame
                    written.extend(write_quick(opt, n, path, args.outdir, args.name,
                                               numbers, log))
                except Exception as exc:
                    log(f"frame {n}: JPEG failed: {exc}")
            inputs = run_scan(args, rawdir, log, numbers=numbers, on_frame=quick)
            if args.dry_run:
                return 0
            if not inputs:
                log("error: no frame could be scanned")
                return 1
        if args.from_pnm or opt.levels_scope == "strip":
            files = develop_strip(inputs, args.outdir, args.name, opt, log, numbers)
        else:       # every frame was finished right after its scan
            files = written
    except (ValueError, OSError, ScanError) as exc:
        log(f"error: {exc}")
        return 1
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    log(f"done: {len(files)} JPEG(s) in {args.outdir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
