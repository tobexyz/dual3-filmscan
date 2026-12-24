"""Pieces shared by the Tk and Qt front ends (no toolkit imports)."""
from __future__ import annotations

FILMS = {"Colour negative": "color-neg", "B&W negative": "bw-neg", "Slide": "slide"}


def scan_args(film_label: str, frames: str, quality: int, name: str,
              start: str = "", overwrite: bool = False, keep_raw: bool = False,
              tiff16: bool = False, autofocus: bool = True,
              pnm_files: list[str] | None = None) -> list[str]:
    """GUI choices as `filmscan scan` options, so the CLI parser is the one
    place that knows defaults and validation."""
    a = ["--film", FILMS[film_label], "--frames", frames,
         "--quality", str(quality), "--name", name]
    if start.strip():
        a += ["--start", start.strip()]
    if overwrite:
        a.append("--overwrite")
    if keep_raw:
        a.append("--keep-raw")
    if tiff16:
        a.append("--tiff16")
    if not autofocus:
        a.append("--no-autofocus")
    if pnm_files:
        a += ["--from-pnm", *pnm_files]
    return a
