"""Output file numbering: prefix, start offset, auto-continue, no silent overwrite.

Frames are numbered by *output number* `<prefix>_<nn>.jpg`. With no explicit
start number the next free number after the highest existing
`<prefix>_<nn>.{jpg,tif}` in the output folder is used, so a second strip
continues the numbering of the first without gaps. Raw scans in `raw/` do not
count: a raw whose pictures were deleted (a bad frame) would otherwise leave a
gap; such a leftover raw is set aside (`park_orphan_raws`) instead of being
overwritten.
"""
from __future__ import annotations

import re
from pathlib import Path

EXTENSIONS = ("jpg", "tif")


def check_prefix(prefix: str) -> str:
    if not prefix or "/" in prefix or "\\" in prefix or prefix in (".", ".."):
        raise ValueError(f"bad file name prefix {prefix!r}")
    return prefix


def existing_numbers(outdir: Path, prefix: str) -> set[int]:
    pat = re.compile(rf"^{re.escape(prefix)}_(\d+)\.({'|'.join(EXTENSIONS)})$")
    found: set[int] = set()
    if outdir.is_dir():
        for f in outdir.iterdir():
            m = pat.match(f.name)
            if m:
                found.add(int(m.group(1)))
    return found


def park_orphan_raws(outdir: Path, prefix: str, numbers: dict[int, int]) -> list[Path]:
    """Rename raw scans `raw/<prefix>_<nn>.pnm` that sit on numbers about to be used
    (their pictures are gone) to `<prefix>_<nn>.unused.pnm`; nothing is lost and
    nothing is overwritten. Returns the new paths."""
    moved = []
    raw = outdir / "raw"
    for num in sorted(set(numbers.values())):
        f = raw / f"{prefix}_{num:02d}.pnm"
        if f.is_file():
            target = raw / f"{prefix}_{num:02d}.unused.pnm"
            i = 2
            while target.exists():
                target = raw / f"{prefix}_{num:02d}.unused{i}.pnm"
                i += 1
            f.rename(target)
            moved.append(target)
    return moved


def assign_numbers(frames: list[int], outdir: Path, prefix: str,
                   start: int | None = None,
                   overwrite: bool = False) -> dict[int, int]:
    """Map each strip frame to its output number (consecutive, in order).

    start=None: continue after the highest existing number. An explicit start
    that would hit existing files raises FileExistsError unless `overwrite`.
    """
    check_prefix(prefix)
    have = existing_numbers(outdir, prefix)
    first = (max(have, default=0) + 1) if start is None else start
    if first < 1:
        raise ValueError("start number must be 1 or higher")
    numbers = {n: first + i for i, n in enumerate(frames)}
    clash = sorted(have & set(numbers.values()))
    if clash and not overwrite:
        raise FileExistsError(
            f"{prefix}_{clash[0]:02d} already exists in {outdir} "
            f"({len(clash)} clash(es)); choose another start number or "
            f"prefix, or allow overwriting")
    return numbers
