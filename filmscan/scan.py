"""Drive `scanimage` (SANE, Dual III backend) to scan single frames.

Needs the avision backend of tobexyz/sane-backend-dual3, branch dual-iii.
Not exercised by the unit tests with real hardware; the command line
building and the error handling are tested with a fake scanimage.
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path


class ScanError(RuntimeError):
    pass


@dataclass(frozen=True)
class ScanSettings:
    device: str | None = None
    resolution: int = 2820
    depth: str = "auto"      # "16", "8" or "auto" (try 16, fall back to 8)
    autofocus: bool = True
    timeout: float = 900.0   # seconds per frame
    scanimage: str = "scanimage"


# The avision backend has no --depth option: the bit depth is part of --mode.
MODES = {16: "16bit Color", 8: "Color"}


def build_command(s: ScanSettings, frame: int, depth: int) -> list[str]:
    cmd = [s.scanimage]
    if s.device:
        cmd += ["-d", s.device]
    cmd += ["--format=pnm", "--mode", MODES[depth],
            "--resolution", str(s.resolution), "--frame", str(frame)]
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


def _run(cmd: list[str], out: Path, timeout: float) -> subprocess.CompletedProcess:
    try:
        with out.open("wb") as fh:
            return subprocess.run(cmd, stdout=fh, stderr=subprocess.PIPE,
                                  timeout=timeout, check=False, env=scan_env())
    except FileNotFoundError as exc:
        raise ScanError(f"{cmd[0]!r} not found: install sane-utils and the "
                        "Dual III backend") from exc
    except subprocess.TimeoutExpired as exc:
        raise ScanError(f"scanimage timed out after {timeout:.0f} s") from exc


def scan_frame(s: ScanSettings, frame: int, out: Path) -> int:
    """Scan one frame into `out` (PNM). Returns the depth that was used."""
    depths = [16, 8] if s.depth == "auto" else [int(s.depth)]
    last = ""
    for i, depth in enumerate(depths):
        cmd = build_command(s, frame, depth)
        res = _run(cmd, out, s.timeout)
        err = res.stderr.decode(errors="replace").strip()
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


def detect_device(scanimage: str = "scanimage", timeout: float = 120.0) -> str | None:
    """Ask `scanimage -L` which device to use (the USB number changes with
    every power cycle). None if no avision scanner is listed."""
    try:
        res = subprocess.run([scanimage, "-L"], capture_output=True, text=True,
                             timeout=timeout, check=False, env=scan_env())
    except FileNotFoundError as exc:
        raise ScanError(f"{scanimage!r} not found: install sane-utils and the "
                        "Dual III backend") from exc
    except subprocess.TimeoutExpired as exc:
        raise ScanError(f"scanimage -L timed out after {timeout:.0f} s") from exc
    return pick_device(parse_device_list(res.stdout))
