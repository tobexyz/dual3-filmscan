"""Scanner maintenance for the Dual III: firmware upload and calibration data.

The scanner keeps no firmware when it is switched off; after power-on it
answers with sense 80/02 ("cover open") until the vendor firmware has been
uploaded. Both functions talk to the unit directly over USB with two small C
helpers (`filmscan/helpers/*.c`, libusb-1.0), ported from the helper tools of
tobexyz/sane-backend-dual3 (branch dual-iii). They are compiled on first use
with `cc` into the user cache directory. Neither helper can run while
`scanimage`/`saned` has the scanner open. Untested on hardware.

The firmware is vendor software and is never part of this repository: the
user points filmscan to their copy of the Minolta software.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

IMAGE_SIZE = 47900
IMAGE_MD5 = "4ff77c4a64263f103141fe842619ae90"    # DS_Dual3.BIN, 47900 bytes
UPLOAD_MD5 = "eacac1bae2b43de7b99df4df82368811"   # the same plus 4 byte checksum
# first bytes of the image, to cut it out of a larger vendor file
SIGNATURE = bytes.fromhex("02004002204300000000000220f90000")
HELPERS = Path(__file__).parent / "helpers"

Log = Callable[[str], None]


class DeviceError(RuntimeError):
    pass


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


def firmware_image(data: bytes) -> bytes | None:
    """The unmodified 47900 byte image if `data` is it, is it plus the 4 byte
    checksum, or contains it (found by its start bytes); else None."""
    if len(data) == IMAGE_SIZE and _md5(data) == IMAGE_MD5:
        return data
    if len(data) == IMAGE_SIZE + 4 and _md5(data) == UPLOAD_MD5:
        return data[:IMAGE_SIZE]
    pos = data.find(SIGNATURE)
    while pos >= 0:
        cand = data[pos:pos + IMAGE_SIZE]
        if len(cand) == IMAGE_SIZE and _md5(cand) == IMAGE_MD5:
            return cand
        pos = data.find(SIGNATURE, pos + 1)
    return None


def find_firmware(path: Path) -> tuple[Path, bytes]:
    """Locate the firmware in `path`: the file DS_Dual3.BIN, any vendor file
    that contains it, or a directory (searched for DS_Dual3.BIN first, then
    for *.dll, *.bin, *.exe). Checked against the known MD5."""
    path = Path(path).expanduser()
    if path.is_file():
        candidates = [path]
    elif path.is_dir():
        files = [p for p in path.rglob("*") if p.is_file()]
        candidates = ([p for p in files if p.name.lower() == "ds_dual3.bin"]
                      + [p for p in files if p.suffix.lower() in (".dll", ".bin", ".exe")])
    else:
        raise DeviceError(f"not found: {path}")
    for f in candidates:
        try:
            img = firmware_image(f.read_bytes())
        except OSError:
            continue
        if img is not None:
            return f, img
    raise DeviceError(
        f"no firmware with MD5 {IMAGE_MD5} found in {path}. It is the file "
        "Firmware/DS_Dual3.BIN (47900 bytes) of the Minolta software.")


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "filmscan"


def build_helper(name: str, log: Log = lambda m: None) -> Path:
    """Compile helpers/<name>.c (once; rebuilt when the source is newer)."""
    src = HELPERS / f"{name}.c"
    if not src.is_file():
        raise DeviceError(f"helper source missing: {src}")
    out = cache_dir() / name
    if out.is_file() and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    cc = os.environ.get("CC") or shutil.which("cc") or shutil.which("gcc")
    if not cc or not shutil.which("pkg-config"):
        raise DeviceError("building the USB helper needs a C compiler, pkg-config and the "
                          "libusb-1.0 headers (Debian/Ubuntu: sudo apt install gcc "
                          "pkg-config libusb-1.0-0-dev)")
    flags = subprocess.run(["pkg-config", "--cflags", "--libs", "libusb-1.0"],
                           capture_output=True, text=True)
    if flags.returncode:
        raise DeviceError("libusb-1.0 development files not found "
                          "(Debian/Ubuntu: sudo apt install libusb-1.0-0-dev)")
    out.parent.mkdir(parents=True, exist_ok=True)
    log(f"building {name} ...")
    tmp = out.with_suffix(".tmp")
    res = subprocess.run([cc, "-Wall", "-O2", "-o", str(tmp), str(src), *flags.stdout.split()],
                         capture_output=True, text=True)
    if res.returncode:
        raise DeviceError(f"compiling {name} failed:\n{res.stderr.strip()}")
    tmp.replace(out)
    return out


def run_helper(argv: list[str], log: Log, cancelled: Callable[[], bool] = lambda: False) -> int:
    """Run a helper and pass its output to `log` line by line. Returns the exit code."""
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace")
    except OSError as exc:
        raise DeviceError(f"cannot run {argv[0]}: {exc}") from exc
    assert proc.stdout is not None
    for line in proc.stdout:
        log(line.rstrip())
        if cancelled():
            proc.terminate()
            break
    return proc.wait()


def _check(rc: int, what: str, hint: str = "") -> None:
    if rc == 0:
        return
    msg = f"{what} failed (exit code {rc})."
    msg += " " + hint if hint else ""
    raise DeviceError(msg)


USB_HINT = ("Check the messages above. Typical causes: the scanner is not found or "
            "you have no permission for the USB device (udev rule or run as root), "
            "or scanimage/saned/another program has it open.")


def upload_firmware(path: Path, log: Log, force: bool = False, save: Path | None = None,
                    cancelled: Callable[[], bool] = lambda: False) -> None:
    """Find the firmware under `path`, verify it and load it into the scanner
    (needs about 30 s: the unit boots after the upload)."""
    found, image = find_firmware(path)
    log(f"firmware: {found} (MD5 {IMAGE_MD5}, {IMAGE_SIZE} bytes, unmodified)")
    if save:
        Path(save).write_bytes(image)
        log(f"saved to {save}")
    helper = build_helper("dual3-fwload", log)
    with tempfile.TemporaryDirectory(prefix="filmscan-fw-") as tmp:
        fw = Path(tmp) / "DS_Dual3.BIN"
        fw.write_bytes(image)
        rc = run_helper([str(helper), *(["--force"] if force else []), str(fw)], log, cancelled)
    _check(rc, "firmware upload", USB_HINT)
    from .scan import clear_device_cache
    clear_device_cache()   # the scanner re-enumerates with a new USB number


def read_calibration(log: Log, save_prefix: str | None = None,
                     cancelled: Callable[[], bool] = lambda: False) -> None:
    """Read the dark and white calibration data of the (empty) scanner and
    log statistics; with `save_prefix` also write <prefix>-dark.raw / -white.raw.
    Read-only: nothing is stored in the scanner. The film holder must be removed."""
    helper = build_helper("dual3-calibrate", log)
    argv = [str(helper)] + (["--save", save_prefix] if save_prefix else [])
    _check(run_helper(argv, log, cancelled), "reading the calibration data", USB_HINT)
