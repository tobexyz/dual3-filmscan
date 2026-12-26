from test_cli import fake_scanimage  # noqa: F401
import pytest
from filmscan import cli
from filmscan.numbering import assign_numbers, existing_numbers
from filmscan.session import Session


def names(d, pat="*.jpg"):
    return sorted(p.name for p in d.glob(pat))


def test_auto_start_empty_folder(tmp_path):
    assert assign_numbers([1, 2, 3], tmp_path, "roll") == {1: 1, 2: 2, 3: 3}


def test_auto_continues_after_highest_and_ignores_other_prefix(tmp_path):
    for n in ("roll_01.jpg", "roll_07.tif", "other_20.jpg", "roll_x.jpg"):
        (tmp_path / n).touch()
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "roll_09.pnm").touch()
    assert existing_numbers(tmp_path, "roll") == {1, 7}      # a raw alone does not count
    assert assign_numbers([1, 2], tmp_path, "roll") == {1: 8, 2: 9}


def test_explicit_start_clash_refused_unless_overwrite(tmp_path):
    (tmp_path / "roll_02.jpg").touch()
    with pytest.raises(FileExistsError):
        assign_numbers([1, 2, 3], tmp_path, "roll", start=1)
    assert assign_numbers([1, 2, 3], tmp_path, "roll", start=1, overwrite=True)[2] == 2
    assert assign_numbers([1, 2], tmp_path, "roll", start=3) == {1: 3, 2: 4}


def test_frame_list_is_numbered_consecutively(tmp_path):
    assert assign_numbers([2, 5], tmp_path, "r", start=10) == {2: 10, 5: 11}


@pytest.mark.parametrize("bad", ["", "a/b", "..", "a\\b"])
def test_bad_prefix(tmp_path, bad):
    with pytest.raises(ValueError):
        assign_numbers([1], tmp_path, bad)


def test_cli_second_strip_continues(neg_frames, tmp_path):
    out = tmp_path / "o"
    args = ["scan", str(out), "--name", "film", "--from-pnm", *map(str, neg_frames)]
    assert cli.main(args) == 0
    assert cli.main(args) == 0
    assert names(out) == [f"film_{i:02d}.jpg" for i in range(1, 7)]


def test_cli_explicit_start_and_no_silent_overwrite(neg_frames, tmp_path, capsys):
    out = tmp_path / "o"
    base = ["scan", str(out), "--from-pnm", *map(str, neg_frames)]
    assert cli.main(base + ["--start", "5"]) == 0
    assert names(out) == ["strip_05.jpg", "strip_06.jpg", "strip_07.jpg"]
    before = (out / "strip_06.jpg").stat().st_mtime_ns
    assert cli.main(base + ["--start", "6"]) == 1      # clash: refused
    assert "already exists" in capsys.readouterr().err
    assert (out / "strip_06.jpg").stat().st_mtime_ns == before
    assert names(out) == ["strip_05.jpg", "strip_06.jpg", "strip_07.jpg"]
    assert cli.main(base + ["--start", "6", "--overwrite"]) == 0


def test_session_numbering_and_raw_names(neg_frames, tmp_path):
    s = Session()
    try:
        s.acquire(["--from-pnm", *map(str, neg_frames), "--keep-raw"])
        out = tmp_path / "o"
        s.save(out, "x")
        s.save(out, "x")
        assert names(out) == [f"x_{i:02d}.jpg" for i in range(1, 7)]
        assert names(out / "raw", "*.pnm") == [f"x_{i:02d}.pnm" for i in range(1, 7)]
        s.set_options(["--from-pnm", *map(str, neg_frames), "--start", "2"])
        with pytest.raises(FileExistsError):
            s.save(out, "x")
    finally:
        s.close()


def test_scan_mode_keep_raw_continues(fake_scanimage, tmp_path):
    out = tmp_path / "o"
    a = ["scan", str(out), "--name", "r", "--frames", "1", "--keep-raw",
         "--scanimage", str(fake_scanimage)]
    assert cli.main(a) == 0 and cli.main(a) == 0
    assert names(out) == [f"r_{i:02d}.jpg" for i in range(1, 3)]
    assert names(out / "raw", "*.pnm") == [f"r_{i:02d}.pnm" for i in range(1, 3)]


def test_numbers_have_no_gap_when_pictures_of_a_bad_frame_were_deleted(tmp_path):
    from filmscan.numbering import park_orphan_raws
    (tmp_path / "raw").mkdir()
    for n in range(1, 9):
        (tmp_path / "raw" / f"roll_{n:02d}.pnm").write_bytes(b"x")
        if n != 8:                                   # the user deleted 08.jpg / 08.tif
            (tmp_path / f"roll_{n:02d}.jpg").touch()
            (tmp_path / f"roll_{n:02d}.tif").touch()
    nums = assign_numbers([1, 2], tmp_path, "roll")
    assert nums == {1: 8, 2: 9}                      # 07 + 1, no gap
    moved = park_orphan_raws(tmp_path, "roll", nums)
    assert [m.name for m in moved] == ["roll_08.unused.pnm"]
    assert not (tmp_path / "raw" / "roll_08.pnm").exists() and moved[0].exists()
    assert park_orphan_raws(tmp_path, "roll", nums) == []
    assert existing_numbers(tmp_path, "roll") == set(range(1, 8))
