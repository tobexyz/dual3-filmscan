import numpy as np
import pytest

from filmscan import imaging
from conftest import BASE, make_scene, scene_to_negative


def test_rotate_is_clockwise():
    a = np.arange(6, dtype=np.float32).reshape(2, 3, 1).repeat(3, axis=2)
    r = imaging.rotate(a, 1)
    assert r.shape == (3, 2, 3)
    # top-left of the result is the bottom-left of the input
    assert r[0, 0, 0] == a[1, 0, 0] and r[0, 1, 0] == a[0, 0, 0]
    assert np.array_equal(imaging.rotate(a, 4), a)


def test_film_base_estimate_close():
    frames = [scene_to_negative(make_scene(seed=s)) for s in range(3)]
    # darkest scene part = thinnest negative = almost the film base
    base = imaging.estimate_film_base(frames, percentile=99.9, stride=1)
    assert np.allclose(base, BASE * 10 ** (-0.06), rtol=0.05)


def test_negative_is_monotonic_and_neutral():
    sc = make_scene()
    neg = scene_to_negative(sc)
    p = imaging.DevelopParams(base=BASE * 10 ** (-0.06), auto_tone=False)
    out = imaging.develop(neg, p).astype(float)
    rows = out.mean(axis=(1, 2))
    assert np.all(np.diff(rows) >= -1)         # scene brightens downwards
    assert rows[-1] > rows[0] + 150            # not inverted: bright stays bright
    # grey ramp stays grey despite the orange mask
    assert np.abs(out[..., 0] - out[..., 2]).mean() < 8


def test_strip_levels_keep_colour_casts():
    frames = [scene_to_negative(make_scene(tint=t, seed=i))
              for i, t in enumerate([(1, 1, 1), (1.0, 0.5, 0.4)])]
    base = imaging.estimate_film_base(frames, 99.9, stride=1)
    dens = [imaging.density(f, base) for f in frames]
    strip = imaging.estimate_levels(dens, stride=1)
    pr = imaging.DevelopParams(base=base, levels=strip, auto_tone=False)
    cast = imaging.develop(frames[1], pr).astype(float).mean(axis=(0, 1))
    assert cast[0] > cast[1] + 20 and cast[0] > cast[2] + 20  # stays reddish
    # per-frame stretch removes the cast again
    pf = imaging.DevelopParams(base=base, auto_tone=False)
    flat = imaging.develop(frames[1], pf).astype(float).mean(axis=(0, 1))
    assert abs(flat[0] - flat[1]) < abs(cast[0] - cast[1])


def test_bw_negative_is_grey():
    neg = scene_to_negative(make_scene(tint=(1.0, 0.6, 0.5)))
    p = imaging.DevelopParams(film="bw-neg", base=BASE, auto_tone=False)
    out = imaging.develop(neg, p)
    assert np.array_equal(out[..., 0], out[..., 1])
    assert np.array_equal(out[..., 1], out[..., 2])
    assert out[-1].mean() > out[0].mean()


def test_slide_is_not_inverted_and_keeps_balance():
    sc = make_scene(tint=(1.0, 0.8, 0.6))       # warm positive, linear light
    p = imaging.DevelopParams(film="slide")     # no base needed
    out = imaging.develop(sc, p).astype(float)
    assert out[-1].mean() > out[0].mean() + 100
    m = out.mean(axis=(0, 1))
    assert m[0] > m[1] > m[2]                    # warm cast kept (linked levels)


def test_negative_needs_base():
    with pytest.raises(ValueError):
        imaging.signal(make_scene(), "color-neg", None)


def test_midtone_target():
    x = np.full((16, 16, 3), 0.2, dtype=np.float32)
    g = imaging.midtone_gamma(x, 0.45)
    assert abs(0.2 ** g - 0.45) < 0.01


def test_flat_image_does_not_crash():
    flat = np.full((16, 16, 3), 0.5, dtype=np.float32)
    out = imaging.develop(flat, imaging.DevelopParams(base=BASE))
    assert out.dtype == np.uint8
