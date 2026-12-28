"""Diagnostic bundle for a failed scan.

The Dual III sometimes stops answering in the middle of a transfer. That is
rare, so every scan keeps its backend debug log (runs/ in the cache dir) and,
when a scan fails, this module copies everything that could explain it into
one directory: ~/.local/share/filmscan/diag/<time>-<what>/ (XDG_DATA_HOME).

Collected, each step best effort (a missing tool or a permission error only
adds a note to summary.txt):
  scan.log        the backend debug output of the failed run (reader timestamps)
  activity.log    tail of the scanimage start/end/keep-alive ping log
  dmesg.txt       kernel log, USB lines and the last 200 lines
  lsusb-t.txt     USB tree
  usb-power.txt   power/control, runtime_status, autosuspend of the scanner
  usbmon.pcapng   only with FILMSCAN_USBMON=1 (see UsbMon): a capture that ran
                  during the scan; deleted again when the scan succeeds
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

VENDOR_PRODUCT = ("0686", "400d")


def diag_root() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "filmscan" / "diag"


def _run(cmd: list[str], timeout: float = 15.0) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"(could not run {' '.join(cmd)}: {exc})\n"
    return (r.stdout or "") + (r.stderr or "")


def usb_power_info() -> str:
    """power/* of the scanner (autosuspend would explain a silent unit)."""
    out = []
    base = Path("/sys/bus/usb/devices")
    try:
        devs = sorted(base.iterdir())
    except OSError:
        return "(no /sys/bus/usb/devices)\n"
    for d in devs:
        try:
            if (d / "idVendor").read_text().strip() != VENDOR_PRODUCT[0] or \
                    (d / "idProduct").read_text().strip() != VENDOR_PRODUCT[1]:
                continue
        except OSError:
            continue
        out.append(f"[{d.name}]")
        for name in ("power/control", "power/runtime_status", "power/autosuspend_delay_ms",
                     "power/runtime_suspended_time", "power/runtime_active_time",
                     "busnum", "devnum", "speed"):
            try:
                out.append(f"{name}: {(d / name).read_text().strip()}")
            except OSError:
                pass
    return "\n".join(out) + "\n" if out else "(scanner not found in sysfs)\n"


def usb_lines(dmesg: str, tail: int = 200) -> str:
    lines = dmesg.splitlines()
    usb = [ln for ln in lines if re.search(r"usb|xhci|ehci|0686", ln, re.I)]
    return ("--- USB related lines ---\n" + "\n".join(usb[-200:]) +
            "\n\n--- last %d lines ---\n" % tail + "\n".join(lines[-tail:]) + "\n")


def collect(what: str, reason: str, run_log: Path | None = None,
            activity_log: Path | None = None, usbmon_file: Path | None = None) -> Path | None:
    """Write the bundle, return its directory (None if it cannot be written)."""
    try:
        d = diag_root() / (time.strftime("%Y%m%d-%H%M%S") + "-" + re.sub(r"\W+", "_", what))
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    notes = [f"what: {what}", f"reason: {reason}", "time: " + time.strftime("%Y-%m-%d %H:%M:%S")]

    def copy(src: Path | None, name: str, tail: int | None = None) -> None:
        if src is None or not src.exists():
            notes.append(f"{name}: not available")
            return
        try:
            if tail:
                (d / name).write_text("\n".join(src.read_text(errors="replace").splitlines()[-tail:]) + "\n")
            else:
                shutil.copyfile(src, d / name)
        except OSError as exc:
            notes.append(f"{name}: {exc}")

    copy(run_log, "scan.log")
    copy(activity_log, "activity.log", tail=200)
    dm = _run(["dmesg", "--ctime"])
    if "Operation not permitted" in dm or "read kernel buffer failed" in dm:
        dm = _run(["journalctl", "-k", "--no-pager", "-n", "400"])
        notes.append("dmesg is restricted: used journalctl -k (may also need privileges)")
    (d / "dmesg.txt").write_text(usb_lines(dm))
    (d / "lsusb-t.txt").write_text(_run(["lsusb", "-t"]))
    (d / "usb-power.txt").write_text(usb_power_info())
    if usbmon_file is not None and usbmon_file.exists():
        try:
            shutil.move(str(usbmon_file), d / "usbmon.pcapng")
        except OSError as exc:
            notes.append(f"usbmon: {exc}")
    (d / "summary.txt").write_text("\n".join(notes) + "\n")
    return d


class UsbMon:
    """Optional capture of the USB bus during a scan (FILMSCAN_USBMON=1).
    Needs `dumpcap` (wireshark) with usbmon access: `sudo modprobe usbmon`,
    and read permission on /dev/usbmonN (AppArmor may need `aa-complain
    dumpcap`). Without that start() does nothing and says why. keep() returns
    the file for the bundle, discard() deletes it after a good scan."""

    def __init__(self, device: str | None, log=lambda m: None) -> None:
        self.device, self.log = device, log
        self.proc: subprocess.Popen | None = None
        self.path: Path | None = None

    def start(self) -> "UsbMon":
        if not os.environ.get("FILMSCAN_USBMON"):
            return self
        m = re.search(r":(\d+):\d+$", self.device or "")
        dumpcap = shutil.which("dumpcap") or shutil.which("tshark")
        if not m or not dumpcap:
            self.log("usbmon capture not started: need a device like avision:libusb:001:004 and dumpcap")
            return self
        bus = int(m.group(1))
        try:
            self.path = diag_root() / f".usbmon-{os.getpid()}.pcapng"
            self.path.parent.mkdir(parents=True, exist_ok=True)
            cmd = [dumpcap, "-q", "-i", f"usbmon{bus}", "-w", str(self.path)]
            self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.5)
            if self.proc.poll() is not None:
                self.log("usbmon capture failed to start (modprobe usbmon? permissions? AppArmor?)")
                self.proc = None
        except OSError as exc:
            self.log(f"usbmon capture not started: {exc}")
        return self

    def _stop(self) -> None:
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            self.proc = None

    def keep(self) -> Path | None:
        self._stop()
        return self.path

    def discard(self) -> None:
        self._stop()
        if self.path is not None:
            self.path.unlink(missing_ok=True)
