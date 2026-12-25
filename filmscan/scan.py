"""Drive `scanimage` (SANE, Dual III backend) to scan single frames.

Needs the avision backend of tobexyz/sane-backend-dual3, branch dual-iii.
Not exercised by the unit tests with real hardware; the command line
building and the error handling are tested with a fake scanimage.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


class ScanError(RuntimeError):
    pass


@dataclass(frozen=True)
class ScanSettings:
    device: str | None = None
    resolution: int = 2820
    depth: str = "8"         # "8", "16" or "auto" (try 16, fall back to 8)
    autofocus: bool = False
    timeout: float = 900.0   # seconds per frame
    scanimage: str = "scanimage"
    focus: int | None = None  # manual focus value; None: the backend's default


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


def log_path() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "filmscan" / "last-scan.log"


class Result:
    def __init__(self, returncode: int, stderr: str) -> None:
        self.returncode, self.stderr = returncode, stderr


def run_streamed(cmd: list[str], stdout_path: Path | None, timeout: float,
                 log: Callable[[str], None] = lambda m: None,
                 cancelled: Callable[[], bool] = lambda: False) -> Result:
    """Run `cmd` with the stdout going to `stdout_path` (or discarded) and the
    stderr streamed line by line into `log`, as it happens, so a hang can be
    seen. The command line is logged first. The process is killed after
    `timeout` seconds or when `cancelled()` turns true."""
    log("$ " + " ".join(cmd))
    keep_debug = bool(os.environ.get("FILMSCAN_SANE_DEBUG"))
    lines: list[str] = []
    try:
        out = stdout_path.open("wb") if stdout_path else open(os.devnull, "wb")
        with out:
            # stdout goes straight to a file (never through a pipe we would have
            # to read in time) and stdin is closed, like in a plain shell run
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=subprocess.PIPE, env=scan_env())
            assert proc.stderr is not None

            def pump() -> None:
                for raw in proc.stderr:  # type: ignore[union-attr]
                    ln = raw.decode(errors="replace").rstrip()
                    lines.append(ln)
                    if ln.strip() and (keep_debug or not _DEBUG_LINE.match(ln)):
                        log(ln)

            t = threading.Thread(target=pump, daemon=True)
            t.start()
            deadline = time.monotonic() + timeout
            reason = ""
            while proc.poll() is None:
                if cancelled():
                    reason = "cancelled"
                elif time.monotonic() > deadline:
                    reason = f"scanimage timed out after {timeout:.0f} s (killed)"
                if reason:
                    proc.kill()
                    break
                time.sleep(0.05)
            proc.wait()
            t.join(2)
    except FileNotFoundError as exc:
        raise ScanError(f"{cmd[0]!r} not found: install sane-utils and the "
                        "Dual III backend") from exc
    if reason:
        raise ScanError(reason)
    return Result(proc.returncode, "\n".join(lines))


def scan_frame(s: ScanSettings, frame: int, out: Path,
               log: Callable[[str], None] = lambda m: None,
               cancelled: Callable[[], bool] = lambda: False) -> int:
    """Scan one frame into `out` (PNM). Returns the depth that was used."""
    depths = [16, 8] if s.depth == "auto" else [int(s.depth)]
    last = ""
    for i, depth in enumerate(depths):
        cmd = build_command(s, frame, depth)
        res = run_streamed(cmd, out, s.timeout, log, cancelled)
        err = res.stderr.strip()
        if res.returncode == 0 and out.exists() and out.stat().st_size > 0:
            return depth
        last = last_error(err) or f"scanimage exit code {res.returncode}"
        try:  # keep the full output for debugging
            lp = log_path()
            lp.parent.mkdir(parents=True, exist_ok=True)
            lp.write_text(" ".join(cmd) + "\n" + err + "\n")
            last += f" (full output: {lp})"
        except OSError:
            pass
        out.unlink(missing_ok=True)
        # only fall back to 8 bit when the mode itself looks refused
        if not (i + 1 < len(depths) and re.search(r"mode|color", last, re.I)):
            break
    raise ScanError(last)


def backend_calibrate(scanimage: str, device: str | None, timeout: float = 300.0,
                      log: Callable[[str], None] = lambda m: None,
                      cancelled: Callable[[], bool] = lambda: False) -> None:
    """The backend's own calibration: with an EMPTY film holder, opening the
    device (`scanimage --help`) makes the avision backend calibrate the
    Dual III exactly the way the following scans expect it. Raises ScanError
    if the holder is still inserted (the backend then skips it)."""
    cmd = [scanimage] + (["-d", device] if device else []) + ["--help"]
    res = run_streamed(cmd, None, timeout, log, cancelled)
    if "film holder is inserted" in res.stderr:
        raise ScanError("a film holder is still inserted: the calibration was skipped. "
                        "Take the holder out and calibrate again.")
    if res.returncode != 0:
        raise ScanError(last_error(res.stderr) or f"scanimage exit code {res.returncode}")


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
                  refresh: bool = False) -> str | None:
    """Ask `scanimage -L` which device to use (the USB number changes with
    every power cycle). None if no avision scanner is listed.

    `scanimage -L` opens the scanner and sends commands to it, so the result
    is cached for the life of the process: later calls (between frames, for
    the calibration) do not talk to the unit again. `refresh=True` asks anew."""
    if not refresh and _device_cache.get(scanimage):
        return _device_cache[scanimage]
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
    _device_cache[scanimage] = dev
    return dev
