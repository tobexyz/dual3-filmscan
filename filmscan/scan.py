"""Drive `scanimage` (SANE, Dual III backend) to scan single frames.

Needs the avision backend of tobexyz/sane-backend-dual3, branch dual-iii.
Not exercised by the unit tests with real hardware; the command line
building and the error handling are tested with a fake scanimage.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import diag


class ScanError(RuntimeError):
    pass


class ScannerNotResponding(ScanError):
    """The unit stopped answering (I/O error): retrying only prolongs the hang."""


IO_ERROR = re.compile(r"Error during device I/O", re.I)
# the device cannot be opened at all: a dead unit, or a stale device name (new USB number)
OPEN_FAILED = re.compile(r"open of device .* failed", re.I)
NOT_RESPONDING_HELP = (
    "Scanner not responding: switch it off, wait 45 s, switch it on, wait 45 s, "
    "upload the firmware if asked, calibrate with an EMPTY holder, then insert the "
    "holder and scan again.")


@dataclass(frozen=True)
class ScanSettings:
    device: str | None = None
    resolution: int = 2820
    depth: str = "8"         # "8", "16" or "auto" (try 16, fall back to 8)
    autofocus: bool = False
    timeout: float = 900.0   # seconds per frame
    scanimage: str = "scanimage"
    focus: int | None = None  # manual focus value; None: the backend's default
    soft_init: bool = False   # experiment: SEND 0x92 before every frame (backend env switch)

    def experiments(self) -> dict[str, str]:
        """Backend environment switches for the experiments, also named in the logs."""
        return {"SANE_AVISION_DUAL3_SOFT_INIT": "1"} if self.soft_init else {}


# The avision backend has no --depth option: the bit depth is part of --mode.
MODES = {16: "16bit Color", 8: "Color"}


def build_command(s: ScanSettings, frame: int, depth: int) -> list[str]:
    cmd = [s.scanimage]
    if s.device:
        cmd += ["-d", s.device]
    cmd += ["--format=pnm", "--mode", MODES[depth],
            "--resolution", str(s.resolution), "--frame", str(frame)]
    if s.focus is not None:
        cmd += ["--focus", str(s.focus)]
    if s.autofocus:
        cmd.append("--autofocus=yes")
    return cmd


def scan_env() -> dict[str, str]:
    """The environment for scanimage. SANE_DEBUG_* variables are dropped so
    that errors stay readable (thousands of debug lines otherwise); set
    FILMSCAN_SANE_DEBUG=1 to keep them."""
    env = dict(os.environ)
    if not env.get("FILMSCAN_SANE_DEBUG"):
        for k in [k for k in env if k.startswith("SANE_DEBUG")]:
            del env[k]
    return env


_DEBUG_LINE = re.compile(r"^\[\d\d:\d\d:\d\d[.\d]*\]|^libusb:")


def last_error(stderr: str) -> str:
    """The last line of scanimage's stderr that is not backend debug output."""
    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    plain = [ln for ln in lines if not _DEBUG_LINE.match(ln)]
    return (plain or lines or [""])[-1]


def activity_path() -> Path:
    return log_path().with_name("activity.log")


def note_activity(text: str) -> None:
    """Timestamped line in activity.log for every scanimage start/end (scans,
    calibrations, keep-alive pings): shows whether two runs ever overlapped."""
    try:
        lp = activity_path()
        lp.parent.mkdir(parents=True, exist_ok=True)
        with lp.open("a") as fh:
            fh.write(time.strftime("%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d} {text}\n")
    except OSError:
        pass


_last_activity = time.monotonic()


def touch_activity() -> None:
    global _last_activity
    _last_activity = time.monotonic()


def idle_seconds() -> float:
    """Seconds since the last scanimage run or keep-alive ping ended."""
    return time.monotonic() - _last_activity


RUNS_KEEP = 30


def runs_dir() -> Path:
    return log_path().parent / "runs"


def archive_run(cmd: list[str], lines: list[str], returncode: int, seconds: float) -> None:
    """One log per scanimage run (with the backend debug output) in
    runs/<time>-<what>.log; the newest RUNS_KEEP are kept and last-scan.log is a
    copy of the latest."""
    what = "frame" + cmd[cmd.index("--frame") + 1] if "--frame" in cmd else (
        "open" if "--help" in cmd else "run")
    try:
        d = runs_dir()
        d.mkdir(parents=True, exist_ok=True)
        text = (" ".join(cmd) + f"\nexit code {returncode} after {seconds:.1f} s\n\n"
                + "\n".join(lines) + "\n")
        name = time.strftime("%Y%m%d-%H%M%S") + f"-{what}.log"
        f = d / name
        i = 2
        while f.exists():
            f = d / (name[:-4] + f"-{i}.log")
            i += 1
        f.write_text(text)
        log_path().write_text(text)
        for old in sorted(d.glob("*.log"))[:-RUNS_KEEP]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


def latest_run_log() -> Path | None:
    try:
        return max(runs_dir().glob("*.log"), key=lambda p: p.stat().st_mtime)
    except (OSError, ValueError):
        return None


def _report_diag(what: str, reason: str, mon: "diag.UsbMon",
                 log: Callable[[str], None]) -> None:
    """A scan failed: save the diagnostic bundle and tell where it is."""
    d = diag.collect(what, reason, latest_run_log(), activity_path(), mon.keep(),
                     usbmon_note=mon.note)
    if d is not None:
        log(f"Diagnostic data saved to {d} (please send this folder if the problem is new)")
    else:
        log(f"WARNING: could not write the diagnostic data to {diag.diag_root()} "
            f"(check the folder permissions); the run logs are in {runs_dir()}")


def log_path() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "filmscan" / "last-scan.log"


class Result:
    def __init__(self, returncode: int, stderr: str) -> None:
        self.returncode, self.stderr = returncode, stderr


def scan_debug_level() -> str:
    """SANE_DEBUG_AVISION for scan runs: the backend's reader timestamps in
    last-scan.log show where a failing scan stopped. FILMSCAN_SCAN_DEBUG=0
    turns it off."""
    return os.environ.get("FILMSCAN_SCAN_DEBUG", "5")


def run_streamed(cmd: list[str], stdout_path: Path | None, timeout: float,
                 log: Callable[[str], None] = lambda m: None,
                 cancelled: Callable[[], bool] = lambda: False,
                 extra_env: dict[str, str] | None = None) -> Result:
    """Run `cmd` exactly like `cmd > stdout_path 2> stderr-file` in a shell:
    stdout and stderr both go straight into files (no pipe whose reader could
    stall the scan), stdin is closed. A thread follows the stderr file and
    passes its lines to `log` as they appear, so a hang can be seen. The
    command line is logged first. The process is killed after `timeout`
    seconds or when `cancelled()` turns true."""
    log("$ " + " ".join(cmd))
    note_activity("run start: " + " ".join(cmd))
    keep_debug = bool(os.environ.get("FILMSCAN_SANE_DEBUG"))
    env = scan_env()
    env.update(extra_env or {})
    errpath = log_path().with_suffix(".stderr")
    try:
        errpath.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        errpath = Path(tempfile.gettempdir()) / "filmscan-scan.stderr"
    lines: list[str] = []
    reason = ""
    started = time.monotonic()
    try:
        out = stdout_path.open("wb") if stdout_path else open(os.devnull, "wb")
        with out, errpath.open("wb") as err:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=err, env=env)
        done = threading.Event()

        def follow() -> None:
            buf = b""
            with errpath.open("rb") as fh:
                while True:
                    chunk = fh.read(65536)
                    if chunk:
                        buf += chunk
                        *complete, buf = buf.split(b"\n")
                        for raw in complete:
                            ln = raw.decode(errors="replace").rstrip()
                            lines.append(ln)
                            if ln.strip() and (keep_debug or not _DEBUG_LINE.match(ln)):
                                log(ln)
                    elif done.is_set():
                        if buf:
                            lines.append(buf.decode(errors="replace").rstrip())
                            log(lines[-1])
                        return
                    else:
                        time.sleep(0.1)

        t = threading.Thread(target=follow, daemon=True)
        t.start()
        deadline = started + timeout
        beat = started + 15
        while proc.poll() is None:
            if time.monotonic() > beat:
                log(f"... scanimage still running ({time.monotonic() - started:.0f} s)")
                beat += 15
            if cancelled():
                reason = "cancelled"
                log("cancel requested")
            elif time.monotonic() > deadline:
                reason = f"scanimage timed out after {timeout:.0f} s"
            if reason:
                note_activity(f"run stop requested: {reason}")
                stop_process(proc, log)
                break
            time.sleep(0.05)
        proc.wait()
        done.set()
        t.join(5)
    except FileNotFoundError as exc:
        raise ScanError(f"{cmd[0]!r} not found: install sane-utils and the "
                        "Dual III backend") from exc
    touch_activity()
    archive_run(cmd, lines, proc.returncode, time.monotonic() - started)
    log(f"scanimage exited with code {proc.returncode} after {time.monotonic() - started:.1f} s")
    note_activity(f"run end: exit {proc.returncode} after {time.monotonic() - started:.1f} s")
    if reason:
        raise ScanError(reason)
    if proc.returncode != 0:   # the backend's last words, also the filtered debug lines
        for ln in [x for x in lines if x.strip()][-8:]:
            if _DEBUG_LINE.match(ln) and not keep_debug:
                log("  " + ln)
    return Result(proc.returncode, "\n".join(lines))


GRACE_INT = 20.0     # seconds scanimage gets after SIGINT to cancel the scan and park the unit
GRACE_TERM = 5.0


def stop_process(proc: subprocess.Popen, log: Callable[[str], None] = lambda m: None) -> None:
    """Stop scanimage the gentle way: SIGINT (the backend cancels and sends the unit
    home), then SIGTERM, SIGKILL only as the last resort. A SIGKILL in the middle of
    a USB transfer can leave the scanner hung."""
    import signal
    for sig, grace, name in ((signal.SIGINT, GRACE_INT, "SIGINT"),
                             (signal.SIGTERM, GRACE_TERM, "SIGTERM")):
        try:
            proc.send_signal(sig)
        except OSError:
            return
        log(f"stopping scanimage ({name}), waiting up to {grace:g} s")
        end = time.monotonic() + grace
        while time.monotonic() < end:
            if proc.poll() is not None:
                return
            time.sleep(0.05)
    log("scanimage did not stop: killing it (the scanner may need a power cycle)")
    proc.kill()


AUTOFOCUS_RESULT = re.compile(r"dual3_autofocus: sharpest line \d+, focus (-?\d+)")


def autofocus_result(stderr: str) -> int | None:
    """The focus value the backend's autofocus chose (from its debug output)."""
    m = AUTOFOCUS_RESULT.findall(stderr)
    return int(m[-1]) if m else None


def scan_frame(s: ScanSettings, frame: int, out: Path,
               log: Callable[[str], None] = lambda m: None,
               cancelled: Callable[[], bool] = lambda: False,
               info: dict | None = None) -> int:
    """Scan one frame into `out` (PNM). Returns the depth that was used."""
    depths = [16, 8] if s.depth == "auto" else [int(s.depth)]
    last = ""
    for i, depth in enumerate(depths):
        cmd = build_command(s, frame, depth)
        mon = diag.UsbMon(s.device, log).start()
        try:
            env = dict(s.experiments())
            if scan_debug_level() != "0":
                env["SANE_DEBUG_AVISION"] = scan_debug_level()
            flags = ",".join(sorted(s.experiments())) or "none"
            note_activity(f"frame {frame}: experiments {flags}")
            if s.experiments():
                log(f"experiments active: {flags}")
            res = run_streamed(cmd, out, s.timeout, log, cancelled, env or None)
        except ScanError as exc:   # cancelled or timed out: no partial raw file may stay behind
            _report_diag(f"frame{frame}", str(exc), mon, log)
            out.unlink(missing_ok=True)   # (it would count as an existing number)
            raise
        err = res.stderr.strip()
        if res.returncode == 0 and out.exists() and out.stat().st_size > 0:
            mon.discard()
            note_activity(f"frame {frame}: OK ({depth} bit), experiments {flags}")
            if info is not None and s.autofocus:
                info["focus"] = autofocus_result(res.stderr)
            return depth
        last = last_error(err) or f"scanimage exit code {res.returncode}"
        note_activity(f"frame {frame}: FAILED ({last}), experiments {flags}")
        if re.search(r"scanner not responding", err, re.I):   # the backend says so itself
            last = f"{last} (the backend reports: scanner not responding)"
        try:  # keep the full output for debugging
            lp = log_path()
            lp.parent.mkdir(parents=True, exist_ok=True)
            tail = ""
            try:
                tail = "\n".join(activity_path().read_text().splitlines()[-40:])
            except OSError:
                pass
            lp.write_text(" ".join(cmd) + "\n" + err + "\n\n--- activity (scanimage runs and keep-alive pings) ---\n"
                          + tail + "\n")
            last += f" (full output: {lp})"
        except OSError:
            pass
        _report_diag(f"frame{frame}", last, mon, log)
        out.unlink(missing_ok=True)
        # only fall back to 8 bit when the mode itself looks refused
        if not (i + 1 < len(depths) and re.search(r"mode|color", last, re.I)):
            break
    raise ScanError(last)


HOLDER_IN = re.compile(r"film holder is inserted|calibration skipped", re.I)


def holder_state(scanimage: str, device: str | None,
                 log: Callable[[str], None] = lambda m: None,
                 cancelled: Callable[[], bool] = lambda: False) -> bool | None:
    """Is a film holder in the unit? A plain open (`scanimage --help`, debug 5) tells:
    with a holder the backend says "film holder is inserted ... calibration skipped",
    without one it runs its empty-holder calibration (about 10 s, harmless). Also wakes
    an idle unit. True / False, or None if the backend output does not tell."""
    cmd = [scanimage] + (["-d", device] if device else []) + ["--help"]
    try:
        res = run_streamed(cmd, None, 150, log, cancelled, {"SANE_DEBUG_AVISION": "5"})
    except ScanError as exc:
        log(f"holder check: {exc}")
        return None
    if HOLDER_IN.search(res.stderr):
        return True
    if "early calibration" in res.stderr:
        return False
    return None


def backend_calibrate(scanimage: str, device: str | None, timeout: float = 300.0,
                      log: Callable[[str], None] = lambda m: None,
                      cancelled: Callable[[], bool] = lambda: False) -> None:
    """The backend's own calibration, which is also the Dual III's vendor
    initialisation: with an EMPTY film holder, opening the device
    (`scanimage --help`) makes the avision backend initialise and calibrate
    the unit. Without this open at the start of a power-on session the scans
    fail with I/O errors, because the backend skips the whole step when a
    holder is inserted. Raises ScanError if the step did not run."""
    cmd = [scanimage] + (["-d", device] if device else []) + ["--help"]
    level = scan_debug_level()
    res = run_streamed(cmd, None, timeout, log, cancelled,
                       {"SANE_DEBUG_AVISION": level} if level != "0" else None)
    if re.search(r"film holder is inserted|calibration skipped|calibration failed", res.stderr):
        raise ScanError("a film holder is still inserted (or the calibration failed): the "
                        "calibration was skipped. Take the holder out, switch the scanner "
                        "off and on, and calibrate again.")
    if res.returncode != 0:
        _report_diag("calibration", last_error(res.stderr) or f"exit code {res.returncode}",
                     diag.UsbMon(None), log)
        raise ScanError(last_error(res.stderr) or f"scanimage exit code {res.returncode}")
    if level != "0" and "early calibration" not in res.stderr:
        raise ScanError("the calibration did not run (no 'early calibration' line in the "
                        "backend output): is the Dual III backend installed?")


_DEVICE_LINE = re.compile(r"device\s+[`'\u2018]([^'\u2019]+)['\u2019]\s+is\s+an?\s+(.*)")
_DUAL3_WORDS = re.compile(r"dual|fs-v3|dimage|minolta", re.I)


def parse_device_list(text: str) -> list[tuple[str, str]]:
    """(name, description) for every line of `scanimage -L`."""
    return [(m.group(1), m.group(2).strip()) for ln in text.splitlines()
            if (m := _DEVICE_LINE.search(ln))]


def pick_device(devices: list[tuple[str, str]]) -> str | None:
    """The Minolta Dual III if listed, else the first avision device."""
    avision = [(n, d) for n, d in devices if n.startswith("avision:")]
    for n, d in avision:
        if _DUAL3_WORDS.search(d):
            return n
    return avision[0][0] if avision else None


_device_cache: dict[str, str | None] = {}


def clear_device_cache() -> None:
    """Forget the detected device (the scanner re-enumerated: power cycle,
    firmware upload)."""
    _device_cache.clear()


def detect_device(scanimage: str = "scanimage", timeout: float = 120.0,
                  refresh: bool = False,
                  log: Callable[[str], None] = lambda m: None) -> str | None:
    """Ask `scanimage -L` which device to use (the USB number changes with
    every power cycle). None if no avision scanner is listed.

    `scanimage -L` opens the scanner and sends commands to it, so the result
    is cached for the life of the process: later calls (between frames, for
    the calibration) do not talk to the unit again. `refresh=True` asks anew."""
    if not refresh and _device_cache.get(scanimage):
        return _device_cache[scanimage]
    log(f"$ {scanimage} -L   (looking for the scanner, up to {timeout:.0f} s)")
    started = time.monotonic()
    try:
        res = subprocess.run([scanimage, "-L"], capture_output=True, text=True,
                             timeout=timeout, check=False, env=scan_env(),
                             stdin=subprocess.DEVNULL)
    except FileNotFoundError as exc:
        raise ScanError(f"{scanimage!r} not found: install sane-utils and the "
                        "Dual III backend") from exc
    except subprocess.TimeoutExpired as exc:
        raise ScanError(f"scanimage -L timed out after {timeout:.0f} s") from exc
    dev = pick_device(parse_device_list(res.stdout))
    log(f"scanimage -L finished after {time.monotonic() - started:.1f} s")
    _device_cache[scanimage] = dev
    return dev


# The Dual III falls asleep after 40-60 s without commands and then needs a minute to
# answer again (or does not answer at all). A short `scanimage --help` every 15 s keeps
# it awake while filmscan itself is not scanning.
KEEPALIVE_INTERVAL = 15.0
KEEPALIVE_MAX_SECONDS = 600.0


def cached_device(scanimage: str = "scanimage") -> str | None:
    """The device name found earlier, or $FILMSCAN_DEVICE; never asks the scanner."""
    return os.environ.get("FILMSCAN_DEVICE") or _device_cache.get(scanimage)


class KeepAlive:
    """Background `scanimage -d DEV --help` (output discarded) every `interval`
    seconds until `stop()` (or `max_seconds`). stop() waits for a ping that is
    in flight, so a real scan never overlaps with a ping. Does nothing without
    a device. Use as a context manager around idle time, never around a scan."""

    def __init__(self, scanimage: str, device: str | None,
                 interval: float | None = None, max_seconds: float | None = None,
                 log: Callable[[str], None] = lambda m: None,
                 ping_timeout: float = 90.0) -> None:
        self.scanimage, self.device, self.log = scanimage, device, log
        self.interval = KEEPALIVE_INTERVAL if interval is None else interval
        self.max_seconds = KEEPALIVE_MAX_SECONDS if max_seconds is None else max_seconds
        self.ping_timeout = ping_timeout
        self.pings = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "KeepAlive":
        if self.device and self._thread is None:
            self.log(f"keeping the scanner awake (scanimage --help every {self.interval:g} s "
                     f"until the scan starts, at most {self.max_seconds / 60:g} min)")
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(self.ping_timeout + 5)
            self._thread = None

    def __enter__(self) -> "KeepAlive":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    def _run(self) -> None:
        end = time.monotonic() + self.max_seconds
        while not self._stop.wait(self.interval):
            if time.monotonic() > end:
                self.log("keep-alive stopped (time limit reached)")
                return
            self._ping()

    def _ping(self) -> None:
        cmd = [self.scanimage, "-d", str(self.device), "--help"]
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, env=scan_env())
        except OSError:
            return
        self.pings += 1
        note_activity(f"keep-alive ping {self.pings} start (pid {proc.pid})")
        started = time.monotonic()
        stop_seen: float | None = None
        while proc.poll() is None:
            if self._stop.is_set() and stop_seen is None:
                stop_seen = time.monotonic()
            # give a ping that is already running time to finish; never leave it behind
            if (stop_seen is not None and time.monotonic() - stop_seen > 30) or \
                    time.monotonic() - started > self.ping_timeout:
                stop_process(proc)
                break
            time.sleep(0.05)
        proc.wait()
        touch_activity()
        note_activity(f"keep-alive ping {self.pings} end: exit {proc.returncode} "
                      f"after {time.monotonic() - started:.1f} s")
