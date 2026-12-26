import numpy as np
import pytest

BASE = np.array([0.80, 0.55, 0.30], dtype=np.float32)  # orange film base


def make_scene(h=96, w=64, tint=(1.0, 1.0, 1.0), seed=0):
    """Scene in 0..1 (linear-ish brightness): a vertical ramp plus noise."""
    rng = np.random.default_rng(seed)
    ramp = np.linspace(0.05, 0.95, h, dtype=np.float32)[:, None]
    scene = np.repeat(ramp, w, axis=1)[..., None] * np.asarray(tint, np.float32)
    scene = scene + rng.normal(0, 0.01, scene.shape).astype(np.float32)
    return np.clip(scene, 0.0, 1.0)


def scene_to_negative(scene, base=BASE, contrast=1.2):
    """Simulate a colour negative: bright scene -> dense film -> little light."""
    dens = scene * contrast
    return (base * 10 ** (-dens)).astype(np.float32)


def to_raw16(x):
    """Transmission float -> uint16 as the scanner delivers it (portrait frame
    lying on its side, i.e. rotated 90 degrees counter-clockwise)."""
    return np.clip(np.rint(np.rot90(x, 1) * 65535), 0, 65535).astype(np.uint16)


@pytest.fixture
def neg_frames(tmp_path):
    """Three synthetic negative frames written as 16 bit PNM files."""
    from filmscan.pnm import write_pnm
    tints = [(1, 1, 1), (1.0, 0.6, 0.5), (0.7, 0.9, 1.0)]  # incl. colour casts
    paths = []
    for i, t in enumerate(tints):
        sc = make_scene(tint=t, seed=i)
        p = tmp_path / f"neg{i + 1}.pnm"
        write_pnm(p, to_raw16(scene_to_negative(sc)))
        paths.append(p)
    return paths


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch):
    """Pauses and retry waits between frames must not slow the tests."""
    import filmscan.cli
    monkeypatch.setattr(filmscan.cli, "sleep_cancellable", lambda s, c=lambda: False: None)
    # no real holder check (an extra scanimage run) unless a test wants one
    import filmscan.scan
    _REAL["holder_state"] = _REAL.get("holder_state") or filmscan.scan.holder_state
    monkeypatch.setattr(filmscan.cli, "holder_state", lambda *a, **k: None)
    monkeypatch.setattr(filmscan.scan, "holder_state", lambda *a, **k: None)


_REAL: dict = {}


@pytest.fixture
def real_holder_state(no_real_sleep):
    return _REAL["holder_state"]


@pytest.fixture(autouse=True)
def fresh_device_cache():
    from filmscan.scan import clear_device_cache
    clear_device_cache()
    yield
    clear_device_cache()
