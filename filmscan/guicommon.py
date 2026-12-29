"""Pieces shared by the Tk and Qt front ends (no toolkit imports)."""
from __future__ import annotations

SETTLE_SECONDS = 20   # wait after inserting the holder, as in the proven sequence

# manual corrections per frame: key (an Adjust field), label, min, max, default, scale
ADJUST_SPECS = [("exposure", "Exposure (EV)", -200, 200, 0, 100),
                ("brightness", "Brightness", -100, 100, 0, 100),
                ("contrast", "Contrast", -100, 100, 0, 100),
                ("warmth", "Warmth (blue - orange)", -100, 100, 0, 100),
                ("tint", "Tint (magenta - green)", -100, 100, 0, 100),
                ("headroom", "Highlight headroom", 0, 50, 10, 100),
                ("dust", "Dust / scratch removal", 0, 100, 0, 100),
                ("crop_l", "Crop left", 0, 45, 0, 100),
                ("crop_r", "Crop right", 0, 45, 0, 100),
                ("crop_t", "Crop top", 0, 45, 0, 100),
                ("crop_b", "Crop bottom", 0, 45, 0, 100)]
ADJUST_NULLABLE = ("headroom", "dust")   # Adjust uses None for "the global value"

FILMS = {"Colour negative": "color-neg", "B&W negative": "bw-neg", "Slide": "slide"}


def scan_args(film_label: str, frames: str, quality: int, name: str,
              start: str = "", overwrite: bool = False, keep_raw: bool = False,
              tiff16: bool = False, autofocus: bool = True,
              autofocus_each: bool = False, rotate180: bool = True, dust: float = 0.0,
              pnm_files: list[str] | None = None, flip: bool = False,
              sixteen_bit: bool = True, focus: str = "",
              resolution: str = "", replace: bool = False,
              soft_init: bool = False) -> list[str]:
    """GUI choices as `filmscan scan` options, so the CLI parser is the one
    place that knows defaults and validation."""
    a = ["--film", FILMS[film_label], "--frames", frames,
         "--quality", str(quality), "--name", name]
    if start.strip():
        a += ["--start", start.strip()]
    if overwrite:
        a.append("--overwrite")
    if replace:
        a.append("--replace")
    if keep_raw:
        a.append("--keep-raw")
    if tiff16:
        a.append("--tiff16")
    a.append("--autofocus" if autofocus else "--no-autofocus")
    if autofocus and autofocus_each:
        a.append("--autofocus-each-frame")
    if focus.strip():
        a += ["--focus", focus.strip()]
    if resolution.strip():
        a += ["--resolution", resolution.strip()]
    a += ["--depth", "16" if sixteen_bit else "8"]
    a.append("--flip" if flip else "--no-flip")
    a += ["--rotate", "180" if rotate180 else "0"]
    if dust > 0:
        a += ["--dust", f"{dust:g}"]
    if soft_init:
        a.append("--soft-init")
    if pnm_files:
        a += ["--from-pnm", *pnm_files]
    return a


GUIDE_TITLE = "Quick guide"
GUIDE = """\
Quick guide — Minolta Dimage Scan Dual III

1. Power on the scanner and wait about 45 seconds. It has no firmware after
   power-on: while it reports "cover open" it is still booting or waiting
   for the firmware.
2. If it needs the firmware (or after every power-on, to be safe): menu
   Scanner > Upload firmware, and choose DS_Dual3.BIN or the folder of the
   Minolta software. This takes about 30 seconds. The scanner's USB device
   number changes afterwards; if you use FILMSCAN_DEVICE, set it again and
   restart.
3. Take the film holder OUT. Calibration reads the dark and white reference
   without film (the scanner itself recalibrates with the holder removed).
   The backend calibrates the scanner when it opens it with an empty
   holder: Press "Calibrate scanner" (or Scanner > Calibrate) for that
   (or let Scan offer it when the scanner is not calibrated yet).
4. When asked, insert the film holder with the strip.
5. Choose the film type (colour negative, B&W negative, slide), the frames to
   scan (6, 1-4 or 2,5), the output folder and the file prefix.
6. Press "Scan strip". Defaults: autofocus on frame 1 (its focus is reused for the other frames), 16 bit
   (untick them for a plain 8 bit scan, or give a manual "Focus" value). This takes one to two minutes per frame. Cancel stops after the current frame.
7. Check the thumbnails. Turn frames that are the wrong way round with the
   rotate buttons. If text or signs in the picture are MIRRORED, the film lay
   the wrong way round: use the flip button (mirror left-right) on that frame.
   The strip comes out of the scanner upside down, so "Rotate all frames by 180°" is on by default
   (untick it if your frames come out right). Tick "Mirror all frames" if every frame is mirrored.
8. Press "Save JPEGs". Existing files are never overwritten silently.

If a scan hangs: the log shows the exact scanimage command; it is stopped
after the timeout (15 minutes per frame, --timeout in the CLI).

Notes: only one program can use the scanner at a time (close scanimage and
saned). Keep the scanner's firmware file out of public repositories. If
something fails, the full scanner output of the last scan is in
~/.cache/filmscan/last-scan.log.
"""

CAL_REMOVE_TITLE = "Calibration"
def stop_worker(thread, cancel, log=lambda m: None, wait: float = 40.0) -> bool:
    """Used when the window is closed or Ctrl+C arrives while something runs: raise the cancel
    flag (scanimage is then stopped gently: SIGINT, SIGTERM, SIGKILL last) and wait for the
    worker thread. True when it finished in time."""
    if thread is None or not thread.is_alive():
        return True
    log("closing: stopping the running scanner command gently …")
    cancel.set()
    thread.join(wait)
    return not thread.is_alive()


CAL_READY_TEXT = ("The scanner is ready. Nothing happens now: change the settings, insert the "
                  "film holder with the strip, then press Scan. The holder is checked when you do.")
CAL_OFFER_TEXT = ("The scanner has not been calibrated since filmscan started. It must be "
                  "calibrated once after every power-on, with the film holder taken OUT. "
                  "Calibrate now (you will be asked to remove and re-insert the holder), "
                  "or scan without calibrating if that was already done.")
CAL_REMOVE_TEXT = ("Remove the film holder from the scanner, then press "
                   "\"Calibrate\". The dark and white reference is read without film.\n\n"
                   "Nothing is stored in the scanner. You can skip this step.")
CAL_INSERT_TEXT = ("Calibration finished. Insert the film holder with the strip now and "
                   "press the button below only when it is in. filmscan then checks that the "
                   "holder is detected before it scans.")
CAL_INSERT_BUTTON = "Holder inserted, continue"
CAL_NOHOLDER_TEXT = ("No film holder was detected in the scanner. Scanning without a holder "
                     "hangs the unit. Insert the holder, then try again.")


def check_holder(log, cancelled=lambda: False):
    """True / False / None (unknown): is a film holder in the scanner? (a plain open)"""
    import os
    from .scan import cached_device, holder_state
    scanimage = os.environ.get("FILMSCAN_SCANIMAGE", "scanimage")
    if os.environ.get("FILMSCAN_NO_HOLDER_CHECK"):
        return None
    return holder_state(scanimage, cached_device(scanimage), log, cancelled)


def find_scanner() -> str:
    """Text for the 'Scanner:' label: $FILMSCAN_DEVICE, else `scanimage -L`
    (the USB number changes with every power cycle, so it is never cached
    for scanning). Never raises."""
    import os

    from .scan import ScanError, detect_device
    forced = os.environ.get("FILMSCAN_DEVICE")
    if forced:
        return f"{forced} (from FILMSCAN_DEVICE)"
    try:
        dev = detect_device(os.environ.get("FILMSCAN_SCANIMAGE", "scanimage"), refresh=True)
    except ScanError as exc:
        return f"not detected: {exc}"
    return dev or "not found: switch the scanner on and upload the firmware, then Refresh"


def run_backend_calibration(log, cancelled=lambda: False) -> None:
    """Calibrate with the backend itself (scanimage --help with an empty
    holder), on the device that is detected now. Raises ScanError."""
    import os

    from .scan import backend_calibrate, detect_device
    scanimage = os.environ.get("FILMSCAN_SCANIMAGE", "scanimage")
    dev = os.environ.get("FILMSCAN_DEVICE") or detect_device(scanimage)
    log(f"scanner: {dev or 'default device'}")
    backend_calibrate(scanimage, dev, log=log, cancelled=cancelled)


def make_keepalive(log):
    """A (not yet started) keep-alive for the detected device; does nothing
    when no device is known."""
    import os

    from .scan import KeepAlive, cached_device
    scanimage = os.environ.get("FILMSCAN_SCANIMAGE", "scanimage")
    return KeepAlive(scanimage, cached_device(scanimage), log=log)
