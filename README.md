# dual3-filmscan

Scan a whole film strip with the Minolta Dimage Scan Dual III on Linux and get
positive JPEGs: one command, all frames, autofocus, rotation, negative
inversion and automatic levels.

It is a thin Python layer on top of SANE: the scanner is driven by
`scanimage` using the Dual III support in the `avision` backend
(<https://github.com/tobexyz/sane-backend-dual3>, branch `dual-iii`). This
program does not know the USB protocol.

**Status: prototype (phase 1).** The image processing is covered by unit tests
(synthetic images, no hardware). The scanning path has *not* been run against a
real scanner by the author of this code; see "What is untested".

## Install

You need Python 3.11+, the Dual III backend (build it from the branch above, see
its documentation for firmware and calibration) and `scanimage` using it.

```sh
git clone https://github.com/tobexyz/dual3-filmscan
cd dual3-filmscan
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[test]'
```

Dependencies are pinned exactly (`numpy`, `Pillow`). No OpenCV yet (it comes
with dust removal in a later phase).

## Use

Before scanning: scanner powered on with firmware loaded and calibrated (empty
holder), then the film holder inserted. Check that `scanimage -L` lists the
scanner.

```sh
# scan 6 frames of a colour negative strip at 2820 dpi (8 bit, no autofocus)
filmscan scan out/ --frames 6 --name roll01

# keep the raw 16 bit scans for re-developing later
filmscan scan out/ --keep-raw

# black and white negative / slide
filmscan scan out/ --film bw-neg
filmscan scan out/ --film slide

# show what would be run, without a scanner
filmscan scan out/ --dry-run

# develop existing raw scans (no scanner needed), e.g. from scanimage
scanimage --format=pnm --mode "16bit Color" --resolution 2820 --frame 3 > t0.pnm
filmscan scan out/ --from-pnm t0.pnm
```

Numbering: `--name PREFIX` (alias `--prefix`) sets the file name prefix. By
default the numbers continue after the highest existing `<prefix>_<nn>` (JPEG,
TIFF or raw PNM, also in `out/raw/`), so the next strip does not overwrite the
last one. `--start N` sets the first number explicitly; frames are numbered
consecutively from there. Existing files are never replaced silently: a clash
is an error unless `--overwrite` is given. (`--rotate-frame` still refers to
the position in the strip, 1..N.) In the GUI: *Prefix*, *First number* (empty
= continue) and *Overwrite*; each Save is numbered anew, so saving the same
strip twice produces a second set of files.

Output: `out/<name>_<nn>.jpg` (default JPEG quality 95, set with
`--quality 1-100`; 4:4:4, sRGB profile, B&W as single channel). Add `--tiff16`
for an additional uncompressed 16 bit TIFF per frame (`<name>_<nn>.tif`, RGB,
or grey for `bw-neg`, sRGB profile embedded when available): that is the
archive format, since JPEG is only 8 bit. The raw PNM files stay in `out/raw/` with `--keep-raw`;
otherwise they are deleted after developing.

Film types (`--film`): `color-neg` (default), `bw-neg`, `slide`. Orientation
is manual: all frames get the fixed 90 degree clockwise turn that the holder
needs; add `--rotate 180` for all frames or `--rotate-frame 3:90` for one.

The scanner is given `--pause` seconds (default 10) between frames; `scanimage -L` is not run between frames. A frame that fails because the scanner says it is busy or not ready is retried `--retries` times (default 4) after 5, 10, 20, 40 s (`--retry-wait`); the device is detected again only if its name looks stale. An I/O error ("Error during device I/O"), an open failure ("open of device … failed", e.g. "Invalid argument") or a backend message "scanner not responding" is *not* retried (an open failure only triggers one new look at the device name, in case the USB number changed): the unit no longer answers, so the strip stops (frames already scanned are kept) with the instruction to switch the scanner off, wait 45 s, switch it on, wait 45 s, calibrate with an empty holder and insert the holder. Any other failure of a frame is reported and skipped; the others continue.
`filmscan scan --help` lists all options.

## GUI

```sh
pip install -e '.[qt]'           # PySide6 (Qt 6), the default GUI
filmscan-gui                     # or: python -m filmscan.gui
```

`filmscan-gui` starts the Qt GUI when PySide6 is installed and otherwise falls
back to a Tk GUI (needs the distro package `python3-tk`, e.g. `sudo apt
install python3-tk`). `--qt` / `--tk` force one of them.

Pick film type, frames, output folder, quality and the optional raw/TIFF
output, then **Scan strip** (needs the scanner) or **Open raw PNM files…**
(no scanner needed). The frames are developed and shown as thumbnails; turn a
frame with the rotate buttons (the preview is re-developed), then **Save
JPEGs**. Qt shows a large preview of the selected frame plus a thumbnail strip; both
GUIs have the same features. The GUI calls the same code as the command line (`filmscan/session.py`
on top of `cli.run_scan` and `pipeline.develop_strip`), so results are
identical to `filmscan scan` with the same options. Every scanned frame is written to `<output folder>/raw/<prefix>_<nn>.pnm` right after it is scanned (so nothing is lost if a later frame fails or the program ends); the raw files are deleted again after **Save JPEGs** only when *Keep raw scans* is unticked. The JPEGs themselves are only written by **Save JPEGs**. Cancel stops after the
current frame. Changing film type or quality after scanning re-develops the
raw scans on the next rotate/save, without scanning again.

### The start sequence (needed once after every power-on)

The backend initialises and calibrates the Dual III only when it opens the
scanner with an **empty** film holder; with a holder inserted it skips that step
and the scan then fails with `Error during device I/O`. The proven sequence
(`tools/dual3-session.sh` in sane-backend-dual3) is: find the scanner, open it
with an empty holder (`scanimage --help`), insert the holder, wait 20 s, scan.
`filmscan scan --calibrate` does exactly that (it asks you to remove and insert
the holder; `--settle S` sets the wait). The GUI does it on request (button *Calibrate scanner*) and
offers it when Scan is pressed and the scanner is not calibrated yet (checkbox *Offer to calibrate when Scan is pressed ...*, on by
default). Do it once per power-on, not for every strip.

The Dual III falls asleep after about 40-60 s without commands and then needs a
minute to answer again, or does not answer at all. Whenever filmscan idles
(waiting for you to insert the holder, the settle time, the pause between
frames, retry waits, developing a preview, and in the GUI the time between the
calibration and the start of the scan, at most 10 minutes) it runs
`scanimage -d DEV --help` every 15 s in the background (output discarded). It
stops before a scan starts and never runs at the same time as a scan.

### Using a separately installed SANE

`$FILMSCAN_SCANIMAGE` and `$FILMSCAN_DEVICE` set the defaults of `--scanimage`
and `--device`. Without a device, a run asks `scanimage -L` once (cached; the GUI's *Refresh* asks again) and takes the
Minolta (else the first `avision:` device), because the USB number changes
after each power cycle; the GUI shows the detected device (*Refresh* looks
again). The firmware and calibration helpers find the scanner by USB id and
need no device name (also for the GUI, which starts the same code). The environment
is passed on to `scanimage` (except `SANE_DEBUG_*`, so that errors stay readable; set `FILMSCAN_SANE_DEBUG=1` to keep them; the full output of a failed scan is in `~/.cache/filmscan/last-scan.log`), so `SANE_CONFIG_DIR` and `LD_LIBRARY_PATH` work as
usual.

## Scanner maintenance: firmware and calibration data

The Dual III keeps no firmware when it is switched off. After power-on it
answers every command with sense 80/02 ("cover open") until the vendor
firmware is uploaded; the unit then boots for about 30 s. filmscan can do this
itself (the helper tools come from the `dual-iii` branch of
`tobexyz/sane-backend-dual3`, where they are no longer kept):

```sh
filmscan firmware /path/to/Minolta/software     # or DS_Dual3.BIN, or a vendor file containing it
filmscan firmware --force DS_Dual3.BIN          # upload even if the unit does not ask for it
filmscan calibrate [--save PREFIX]              # read dark/white calibration data (empty holder)
```

The calibration the GUI asks for is the backend's own: with an empty holder, opening the device with `scanimage --help` makes the avision backend calibrate the Dual III; with the holder still inserted it skips this and filmscan says so. `Scanner > Read raw calibration data` (and `filmscan calibrate`) is the diagnostic libusb helper; do not run it right before a scan. Every scanimage call is logged with its exact command line, stderr is streamed live into the log window, and a scan that exceeds `--timeout` (default 900 s per frame) is killed with a clear error. Nothing is calibrated on its own at start: press *Calibrate scanner* when you are ready, or press Scan / Scan one frame, which offers it when the scanner is not calibrated yet (calibrate now, scan without calibrating, or cancel; the offer can be switched off with the checkbox). Calibrating means: remove the holder, calibrate, insert the holder, and **Help > Quick guide** shows the whole procedure. Use the **Scanner** menu: *Upload firmware from file…*, *Upload
firmware from Minolta software folder…* and *Read calibration data…*. The
firmware file is searched by its MD5 (`4ff77c4a…`, 47900 bytes) and sent
unmodified; the firmware itself is vendor software and is not part of this
repository. `calibrate` is a read-only diagnostic: it reads the dark and white
data of the empty scanner, prints statistics and optionally saves the raw data.
The scanner calibrates itself during a scan; nothing is written to it.

Both use two small C programs (`filmscan/helpers/`) that talk to the scanner
over USB with libusb-1.0. They are compiled on first use into
`~/.cache/filmscan/`, which needs `gcc`, `pkg-config` and the libusb headers
(Debian/Ubuntu: `sudo apt install gcc pkg-config libusb-1.0-0-dev`), and
permission for the USB device (udev rule or root). Close `scanimage`/`saned`
first, as only one program can use the scanner.

## What is untested

Everything that needs the scanner (firmware upload and calibration reading included, only compiled and run against a missing scanner; the GUI's *Scan strip* button; the
GUIs were only exercised with raw PNM files, headless: Qt with
`QT_QPA_PLATFORM=offscreen`, Tk under a virtual X server):

* `scanimage` option names and values (`--frame` is assumed to count from 1,
  `--autofocus=yes` and `--focus N`, autofocus is OFF by default (`--autofocus` turns it on; the plain `--mode/--resolution/--frame` sequence is the one proven on the hardware); the bit depth is chosen with `--mode`: `16bit Color`, or
  `Color` for 8 bit, since the backend has no `--depth`), whether the backend
  accepts 16 bit at 2820 dpi (`--depth auto` falls back to the 8 bit mode if the
  error mentions the mode),
  the time and timeout per frame (default 900 s), and behaviour after the last
  frame.
* The film base estimate on real film (see `docs/pipeline.md`): it assumes the
  scan window shows some unexposed or thin film. If the colours look wrong, give
  the base manually with `--base R,G,B` (raw 16 bit values of an unexposed area).
* Slides and black and white film: processing follows the usual maths but was
  only tested with synthetic images.

Not implemented yet: sharpening, automatic orientation. See `docs/pipeline.md`.

## Tests

```sh
python -m pytest              # the GUI test is skipped without tkinter/display
xvfb-run -a python -m pytest  # runs the Tk test headless
QT_QPA_PLATFORM=offscreen python -m pytest  # Qt tests (need the qt extra)
```

## Legal

GPL-3.0-or-later, see `LICENSE`. This repository must never contain the
scanner firmware (`DS_Dual3.BIN`), USB captures or personal scans.

## Orientation and progressive results

Frames are rotated by 180° by default (`--rotate 0` turns that off; the strip comes out of the scanner upside down) and are not mirrored; use `--flip`, or tick "Mirror all frames" in the GUIs, to mirror all of them. `--flip-frame N` toggles one frame, the GUI has a per-frame flip button.

Every frame is developed completely (JPEG, optional 16 bit TIFF) right after it was scanned, with film base and levels taken from that frame alone; the outer 8 % of the frame (rebate, holder edge) is ignored for the statistics. There is no second pass at the end. `--levels strip` restores the old behaviour (one strip-wide base and levels, developed at the end). `--headroom` (default 0.10) keeps highlights below white, `--exposure EV` shifts the brightness.

With `--autofocus` the focus is searched only on the first scanned frame. The value the backend reports (`dual3_autofocus: ... focus F`, needs the default scan debug output) is passed as `--focus F` to the remaining frames. `--autofocus-each-frame` (GUI: "Autofocus every frame") focuses every frame instead.

## Adjusting a frame (both GUIs)

Select a frame (Qt: thumbnail list; Tk: click a thumbnail) and use the sliders: exposure (EV), brightness, contrast, warmth, tint, highlight headroom, dust removal and crop (left, right, top, bottom; percent of the picture). The preview is re-developed from the raw scan (a sub-sampled copy, so it is instant); double-click a slider to reset it. "Apply to all frames" copies the settings of the selected frame. "Save JPEGs" develops the full-size images from the raw scans with the corrections; the raw files and the 16 bit TIFF are never modified by the sliders' preview.

## Dust and scratch removal

`--dust S` (0..1, default 0 = off, try 0.5) replaces small bright or dark specks, hairs and thin scratches by the local median of the picture. Only pixels that differ strongly from their surroundings (plus a 2 px margin) are changed, but very fine picture detail such as stars or specular highlights can be affected at high values. The Qt GUI has a "Dust / scratch removal" slider per frame; its preview works on a reduced copy and is only indicative, the saved image is processed at full resolution.

The GUIs also have a "Dust removal" setting (applied to every frame, including the JPEG written right after each scan; the per-frame slider overrides it) and a full-screen viewer: click the preview (Qt) or double-click a thumbnail / press "View full size" (Tk). The viewer shows the frame at full resolution with all corrections; click toggles fit / 100 %, the wheel zooms (Qt), drag pans, Esc closes.

## Logs, waking the unit, stopping scans

- Every scanimage run (scans, calibration, wake-up opens) writes its own log with the backend debug output to `~/.cache/filmscan/runs/<time>-<what>.log` (newest 30 kept); `last-scan.log` is a copy of the latest. `activity.log` lists every run and keep-alive ping with times.
- Experiments (Advanced): "soft init before every frame" (or `--soft-init` in the CLI) sets `SANE_AVISION_DUAL3_SOFT_INIT=1` for scanimage, so the backend sends SEND 0x92 before each frame. Every frame writes a line to `~/.cache/filmscan/activity.log` with the active experiment, the result (OK/FAILED and why), and the run log in `runs/` has the backend debug output; the time is in the run log's header.
- When a scan fails, filmscan also saves a diagnostic bundle to `~/.local/share/filmscan/diag/<time>-frameN/` and says so in the log: the backend log of the run (reader timestamps and byte counts), the activity log, USB lines of `dmesg`, `lsusb -t` and the scanner's `power/control`/`runtime_status` (autosuspend). Set `FILMSCAN_USBMON=1` to also capture the USB bus during every scan (needs `sudo modprobe usbmon`, `dumpcap` and read access to `/dev/usbmonN`; on AppArmor systems `sudo aa-complain dumpcap`); the capture is deleted after a good scan and kept in the bundle after a failed one.
- If the unit has been idle for more than 30 s when a scan starts (for example after changing the film holder), filmscan first opens it once with a plain `scanimage --help` to wake it. After a strip the GUIs remind you: take the holder out, insert the next, press Scan strip.
- Cancel and timeouts stop scanimage gently: SIGINT (20 s to cancel and send the unit home), then SIGTERM, SIGKILL only as the last resort. The log shows "cancel requested" when the Cancel button (or a timeout) was the reason.
- "Fixed focus" (`--focus N`, GUI field) switches the autofocus off and scans every frame at that focus. Without it the autofocus runs on the first frame only (`--autofocus-each-frame`: every frame).
- Empty or cut-off raw files of failed scans are deleted, never counted; whole raws whose pictures were deleted are renamed `..._NN.unused.pnm`.

## Never scan without a holder

A scan without a film holder hangs the unit (power cycle needed). So:
- In the GUIs, "Calibrate scanner" only calibrates (holder out) and then says the scanner is ready; nothing else happens, so you can set everything up in peace. When you press Scan, the holder is checked first (no holder: warning with *Check again* / *Cancel*), then the rest of the 20 s settle time since the calibration is waited with keep-alive pings, then the scan starts. If Scan itself offers to calibrate, you are asked to put the holder back in before the check. The CLI waits for Enter (`--calibrate`).
- filmscan then looks whether the unit really sees the holder (a plain `scanimage --help`: with a holder the backend reports "film holder is inserted"; without one it would run its empty-holder calibration). If none is detected it asks again instead of going on. Keep-alive pings start only after that, and the 20 s settle time after it.
- Every scan also checks the holder before the first frame and stops with a clear message if there is none (`--no-holder-check` turns that off).

## Scanning a single frame

CLI: `filmscan scan OUTDIR --frames 3-3` scans only frame 3 (a bare `3` means
frames 1..3). The holder check, calibration and autofocus work as for a strip
(autofocus runs for that frame unless `--focus N` is given). By default the
picture gets the next free number and nothing is overwritten; add `--replace`
to redo a picture: frame N then replaces `<prefix>_<N>` (with `--start S`,
frame N replaces `<prefix>_<N+S-1>`).

GUI layout (Qt and Tk): the settings are grouped as *Scanner* (status, Refresh,
Calibrate scanner), *Film* (type, and the choice **Whole strip** with a frames
field or **Single frame** with a frame number), *Output*, *Scan quality* and
*Development* (rotate, mirror, dust). One scan button follows the choice
("Scan strip" / "Scan frame 3"). Rarely needed options are folded under
*Advanced*: fixed focus, replace the existing picture (single frame), allow
overwriting files, and the offer to calibrate before scanning. In both GUIs: set *Single frame*, tick
*Replace the existing picture of that frame* if wanted, and press *Scan one
frame*. The thumbnail list then shows only the new scan.

## Window, quitting and kept raw scans

The window is capped to the usable screen area, centred, and remembers its size
(never restoring more than fits). The Qt page scrolls when the window is small.
Quit with Scanner > Quit or Ctrl+Q, or press Ctrl+C in the terminal: a running
scanimage is stopped gently (SIGINT, then SIGTERM, SIGKILL last) before the
program ends. With *Keep raw scans* off, Save moves the raw scans out of the
output folder but the session keeps them (full-size view, sliders, saving
again) until you scan again or quit. A raw scan that is really gone gives a
message instead of an error trace.
