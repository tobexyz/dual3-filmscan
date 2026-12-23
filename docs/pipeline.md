# Processing pipeline

All steps in `filmscan/imaging.py` and `filmscan/pipeline.py`.

1. **Scan** each frame with `scanimage` (16 bit, 2820 dpi, `--autofocus=yes`).
   Raw data is transmission: bright = much light through the film.
2. **Rotate** 90 degrees clockwise (the frame is scanned lying), then the
   optional manual extra rotation.
3. **Film base** (negatives only): per channel, a high percentile (default 99)
   over all frames of the strip. One base for the whole strip keeps colours
   consistent. Override with `--base R,G,B`.
4. **Signal** where larger = brighter in the final picture:
   * `color-neg`: density `-log10(raw / base)` per channel (removes the orange mask)
   * `bw-neg`: mean of the three channel densities, written as a grey JPEG
   * `slide`: the transmission itself (no inversion, no mask)
5. **Levels**: black/white point from percentiles (0.5 / 99.5) of the signal,
   per channel, over the whole strip (`--levels strip`, default) or per frame.
   Slides use the same levels for all channels, so the colour balance of the film
   is kept; slides are then sRGB-encoded (transmission is linear light).
6. **Mid-tone**: an exponent moves the median luma to a target (0.45).
   Default on for negatives, off for slides (`--auto-tone`, `--no-auto-tone`).
7. **Output**: JPEG (quality 95, sRGB profile, 2820 dpi in the header) and
   optionally (`--tiff16`) a 16 bit TIFF made from the same tone-mapped data.

Difference to `tools/dual3-negative.sh` in the SANE fork: that script stretches
every channel of every image on its own, which colours images with a colour
dominance wrongly. Here the base and (by default) the levels are shared by the
strip.

Planned: software dust removal (the Dual III has no infrared channel), sharpening,
orientation suggestions, libsane instead of `scanimage`.
