"""Drive `scanimage` (SANE, Dual III backend) to scan single frames.

Needs the avision backend of tobexyz/sane-backend-dual3, branch dual-iii.
Not exercised by the unit tests with real hardware; the command line
building and the error handling are tested with a fake scanimage.
"""
from __future__ import annotations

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


def build_command(s: ScanSettings, frame: int, depth: int) -> list[str]:
    cmd = [s.scanimage]
    if s.device:
        cmd += ["-d", s.device]
    cmd += ["--format=pnm", "--mode", "Color", "--depth", str(depth),
            "--resolution", str(s.resolution), "--frame", str(frame)]
    if s.autofocus:
        cmd.append("--autofocus=yes")
    return cmd


def _run(cmd: list[str], out: Path, timeout: float) -> subprocess.CompletedProcess:
    try:
        with out.open("wb") as fh:
            return subprocess.run(cmd, stdout=fh, stderr=subprocess.PIPE,
                                  timeout=timeout, check=False)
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
        last = err or f"scanimage exit code {res.returncode}"
        out.unlink(missing_ok=True)
        # only fall back to 8 bit when the depth itself looks refused
        if not (i + 1 < len(depths) and "depth" in err.lower()):
            break
    raise ScanError(last)
