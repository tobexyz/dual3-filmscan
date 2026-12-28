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
    cli.main(["scan", str(tmp_path / "cli"), "--rotate-frame", "2:0",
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


def test_session_flip_toggle(session, neg_frames, tmp_path):
    import numpy as np
    from PIL import Image
    session.acquire(["--from-pnm", *map(str, neg_frames), "--frames", "3"])
    session.preview()
    a = np.asarray(Image.open(session.previews[2])).astype(int)
    session.flip(2)
    session.preview()
    b = np.asarray(Image.open(session.previews[2])).astype(int)
    assert np.abs(b - a[:, ::-1]).mean() < 4 and not np.array_equal(a, b)
    session.flip(2)                       # toggled back
    session.preview()
    assert np.array_equal(np.asarray(Image.open(session.previews[2])).astype(int), a)
    # with --flip given, the toggle un-mirrors
    session.set_options(["--flip", "--from-pnm", *map(str, neg_frames)])
    session.flip(1)
    session.preview()
    c = np.asarray(Image.open(session.previews[1])).astype(int)
    session.flip(1)
    session.preview()
    d = np.asarray(Image.open(session.previews[1])).astype(int)
    assert np.abs(c - d[:, ::-1]).mean() < 4
    with pytest.raises(ValueError):
        session.flip(9)


def test_scanned_frames_are_saved_raw_immediately(session, tmp_path):
    from test_cli import fake_scanimage  # noqa: F401  (fixture function reused below)
    import test_cli
    # frame 2 of the fake scanner fails; frames 1 and 3 must be on disk at once
    neg = tmp_path / "frame.pnm"
    from filmscan.pnm import write_pnm
    from conftest import make_scene, scene_to_negative
    write_pnm(neg, (scene_to_negative(make_scene()) * 255).astype(np.uint8))
    import stat, sys, textwrap
    sc = tmp_path / "scanimage"
    sc.write_text(f"#!{sys.executable}\n" + test_cli.FAKE_OPTIONS + textwrap.dedent(f"""\
        if seen["--frame"] == "2":
            sys.stderr.write("scanimage: frame 2 is not available\\\\n"); sys.exit(1)
        sys.stdout.buffer.write(open({str(neg)!r}, "rb").read())
        """))
    sc.chmod(sc.stat().st_mode | stat.S_IEXEC)
    out = tmp_path / "out"
    extra = ["--frames", "3", "--name", "roll", "--scanimage", str(sc), "--retries", "0",
             "--keep-raw"]
    session.acquire(extra, outdir=out)
    assert sorted(p.name for p in (out / "raw").glob("*.pnm")) == ["roll_01.pnm", "roll_03.pnm"]
    assert sorted(q.name for q in out.glob("*.jpg")) == ["roll_01.jpg", "roll_03.jpg"]   # JPEG right after each frame
    assert session.problems and "Frame 2" in session.problems[0]
    session.preview()
    assert sorted(session.previews) == [1, 3]
    files = session.save(out, "roll")
    assert sorted(f.name for f in files) == ["roll_01.jpg", "roll_03.jpg"]   # same numbers as the raws
    assert (out / "raw" / "roll_03.pnm").exists()      # kept
    # a second strip continues the numbering
    session.acquire(["--frames", "1", "--name", "roll", "--scanimage", str(sc), "--keep-raw"],
                    outdir=out)
    assert (out / "raw" / "roll_04.pnm").exists()


def test_raw_autosave_is_removed_after_save_without_keep_raw(session, tmp_path):
    import stat, sys, test_cli
    from filmscan.pnm import write_pnm
    from conftest import make_scene, scene_to_negative
    neg = tmp_path / "frame.pnm"
    write_pnm(neg, (scene_to_negative(make_scene()) * 255).astype(np.uint8))
    sc = tmp_path / "scanimage"
    sc.write_text(f"#!{sys.executable}\n" + test_cli.FAKE_OPTIONS
                  + f"sys.stdout.buffer.write(open({str(neg)!r}, 'rb').read())\n")
    sc.chmod(sc.stat().st_mode | stat.S_IEXEC)
    out = tmp_path / "out"
    session.acquire(["--frames", "2", "--scanimage", str(sc)], outdir=out)
    assert len(list((out / "raw").glob("*.pnm"))) == 2    # safe even before saving
    session.preview()
    session.save(out)
    assert sorted(p.name for p in out.glob("*.jpg")) == ["strip_01.jpg", "strip_02.jpg"]
    assert not (out / "raw").exists()


def test_each_frame_is_previewed_right_after_it_is_scanned(session, tmp_path):
    import stat, sys, test_cli
    from filmscan.pnm import write_pnm
    from conftest import make_scene, scene_to_negative
    neg = tmp_path / "frame.pnm"
    write_pnm(neg, (scene_to_negative(make_scene()) * 255).astype(np.uint8))
    sc = tmp_path / "scanimage"
    sc.write_text(f"#!{sys.executable}\n" + test_cli.FAKE_OPTIONS
                  + f"sys.stdout.buffer.write(open({str(neg)!r}, 'rb').read())\n")
    sc.chmod(sc.stat().st_mode | stat.S_IEXEC)
    seen = []

    def on_preview(n):
        # at this moment only frames 1..n exist: the preview is there before the next scan starts
        seen.append((n, sorted(session.previews), session.previews[n].is_file(),
                     Image.open(session.previews[n]).size))

    session.acquire(["--frames", "3", "--scanimage", str(sc), "--pause", "0"],
                    outdir=tmp_path / "o", on_preview=on_preview)
    assert [s[:3] for s in seen] == [(1, [1], True), (2, [1, 2], True), (3, [1, 2, 3], True)]
    assert seen[0][3] == (96, 64)     # developed (the synthetic raw is not pre-rotated)
    session.preview()                 # the strip-consistent preview replaces the quick ones
    assert sorted(session.previews) == [1, 2, 3]


def test_viewer_sliders_and_second_save_work_after_raws_were_removed(session, tmp_path):
    """Without 'keep raw' the raws leave the output folder at Save, but this session
    keeps working from them: viewer, sliders, another Save."""
    import stat, sys, test_cli
    from filmscan.pnm import write_pnm
    from filmscan.session import RawMissing
    from filmscan.pipeline import Adjust
    from conftest import make_scene, scene_to_negative
    neg = tmp_path / "frame.pnm"
    write_pnm(neg, (scene_to_negative(make_scene()) * 255).astype(np.uint8))
    sc = tmp_path / "scanimage"
    sc.write_text(f"#!{sys.executable}\n" + test_cli.FAKE_OPTIONS
                  + f"sys.stdout.buffer.write(open({str(neg)!r}, 'rb').read())\n")
    sc.chmod(sc.stat().st_mode | stat.S_IEXEC)
    out = tmp_path / "out"
    session.acquire(["--frames", "2", "--scanimage", str(sc)], outdir=out)
    session.preview()
    session.save(out)
    assert not (out / "raw").exists()                       # not kept in the output folder
    assert session.render_full(1).is_file()                 # the full-size viewer still works
    session._small.clear()
    assert session.adjusted_preview(2).ndim == 3            # so do the slider previews
    session.set_adjust(2, Adjust(exposure=-1.0))
    files = session.save(out)                               # and saving again (same pictures)
    assert sorted(f.name for f in files) == ["strip_01.jpg", "strip_02.jpg"]
    # a raw that really vanished gives a message, not a FileNotFoundError traceback
    for _, p in session.inputs:
        p.unlink()
    session._small.clear()
    with pytest.raises(RawMissing, match="frame 1 is no longer available"):
        session.render_full(1)
    with pytest.raises(RawMissing):
        session.adjusted_preview(2)
    with pytest.raises(RawMissing):
        session.save(out)
