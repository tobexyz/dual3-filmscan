import numpy as np
import pytest
from PIL import Image

from filmscan.session import Session


@pytest.fixture
def session():
    s = Session()
    yield s
    s.close()


def test_load_preview_save(session, neg_frames, tmp_path):
    session.acquire(["--from-pnm", *map(str, neg_frames)])
    prev = session.preview()
    assert sorted(prev) == [1, 2, 3]
    assert Image.open(prev[1]).size == (64, 96)
    files = session.save(tmp_path / "out", "roll")
    assert [f.name for f in files] == ["roll_01.jpg", "roll_02.jpg", "roll_03.jpg"]


def test_rotate_single_frame_matches_cli_rotate_frame(session, neg_frames, tmp_path):
    from filmscan import cli
    session.acquire(["--from-pnm", *map(str, neg_frames)])
    session.rotate(2, 90)
    session.rotate(2, 90)
    out = session.save(tmp_path / "gui")
    cli.main(["scan", str(tmp_path / "cli"), "--rotate-frame", "2:180",
              "--from-pnm", *map(str, neg_frames)])
    gui2 = np.asarray(Image.open(out[1]), dtype=int)
    cli2 = np.asarray(Image.open(tmp_path / "cli" / "strip_02.jpg"), dtype=int)
    assert np.array_equal(gui2, cli2)
    # other frames untouched
    assert np.array_equal(np.asarray(Image.open(out[0])),
                          np.asarray(Image.open(tmp_path / "cli" / "strip_01.jpg")))


def test_rotation_keeps_across_option_change_and_changes_size(session, neg_frames, tmp_path):
    session.acquire(["--from-pnm", *map(str, neg_frames)])
    session.rotate(1, 90)
    session.set_options(["--film", "bw-neg", "--from-pnm", *map(str, neg_frames),
                         "--tiff16", "--keep-raw"])
    out = session.save(tmp_path / "o")
    im = Image.open(out[0])
    assert im.mode == "L" and im.size == (96, 64)   # rotated, grey
    assert (tmp_path / "o" / "strip_01.tif").is_file()
    assert (tmp_path / "o" / "raw").is_dir()


def test_bad_inputs(session, tmp_path):
    with pytest.raises(ValueError):
        session.acquire(["--from-pnm", str(tmp_path / "nope.pnm")])
    with pytest.raises(ValueError):
        session.rotate(1, 45)


def test_scan_path_with_fake_scanimage(session, tmp_path):
    # no scanner: a missing scanimage binary must raise a clear error
    with pytest.raises(ValueError):
        session.acquire(["--scanimage", str(tmp_path / "missing"), "--frames", "1"])
