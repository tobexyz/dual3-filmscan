import stat
import sys
import textwrap

import numpy as np
import pytest
from PIL import Image

from filmscan import cli
from filmscan.scan import ScanSettings, build_command
from filmscan.pnm import write_pnm
from conftest import make_scene, scene_to_negative, to_raw16


def test_from_pnm_writes_jpegs(neg_frames, tmp_path):
    out = tmp_path / "out"
    rc = cli.main(["scan", str(out), "--from-pnm", *map(str, neg_frames)])
    assert rc == 0
    files = sorted(out.glob("strip_*.jpg"))
    assert [f.name for f in files] == ["strip_01.jpg", "strip_02.jpg", "strip_03.jpg"]
    im = Image.open(files[0])
    assert im.mode == "RGB" and im.size == (64, 96)  # rotated back to portrait
    assert im.info["dpi"][0] == 2820


def test_from_pnm_bw_gives_grey_jpeg(neg_frames, tmp_path):
    rc = cli.main(["scan", str(tmp_path / "o"), "--film", "bw-neg",
                   "--from-pnm", str(neg_frames[0])])
    assert rc == 0 and Image.open(tmp_path / "o" / "strip_01.jpg").mode == "L"


def test_from_pnm_slide(tmp_path):
    p = tmp_path / "s.pnm"
    write_pnm(p, to_raw16(make_scene()))
    rc = cli.main(["scan", str(tmp_path / "o"), "--film", "slide", "--from-pnm", str(p)])
    a = np.asarray(Image.open(tmp_path / "o" / "strip_01.jpg"))
    assert rc == 0 and a[-1].mean() > a[0].mean()


def test_rotate_frame_option(neg_frames, tmp_path):
    out = tmp_path / "o"
    cli.main(["scan", str(out), "--rotate-frame", "2:90", "--from-pnm", *map(str, neg_frames[:2])])
    assert Image.open(out / "strip_01.jpg").size == (64, 96)
    assert Image.open(out / "strip_02.jpg").size == (96, 64)


def test_missing_input_is_an_error(tmp_path):
    assert cli.main(["scan", str(tmp_path), "--from-pnm", str(tmp_path / "nope.pnm")]) == 2


def test_parse_frames():
    assert cli.parse_frames("3") == [1, 2, 3]
    assert cli.parse_frames("2-3,6") == [2, 3, 6]
    with pytest.raises(Exception):
        cli.parse_frames("0-2")


def test_build_command():
    cmd = build_command(ScanSettings(device="avision:libusb:001:004"), 3, 16)
    assert cmd == ["scanimage", "-d", "avision:libusb:001:004", "--format=pnm",
                   "--mode", "Color", "--depth", "16", "--resolution", "2820",
                   "--frame", "3", "--autofocus=yes"]
    assert "--autofocus=yes" not in build_command(ScanSettings(autofocus=False), 1, 8)


def test_dry_run_prints_commands(capsys, tmp_path):
    assert cli.main(["scan", str(tmp_path), "--frames", "2", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert out.count("scanimage") == 2 and "--frame 2" in out


@pytest.fixture
def fake_scanimage(tmp_path):
    """A scanimage stand-in: refuses 16 bit, fails frame 2, else writes a PNM."""
    neg = tmp_path / "frame.pnm"
    write_pnm(neg, (scene_to_negative(make_scene()) * 255).astype(np.uint8)[:, :, :])
    script = tmp_path / "scanimage"
    script.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import sys
        a = sys.argv[1:]
        if "16" in a[a.index("--depth") + 1:a.index("--depth") + 2]:
            sys.stderr.write("scanimage: depth: Invalid argument\\n"); sys.exit(1)
        if a[a.index("--frame") + 1] == "2":
            sys.stderr.write("scanimage: Error during device I/O\\n"); sys.exit(1)
        sys.stdout.buffer.write(open({str(neg)!r}, "rb").read())
        """))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


def test_scan_mode_with_fake_scanner(fake_scanimage, tmp_path, capsys):
    out = tmp_path / "out"
    rc = cli.main(["scan", str(out), "--frames", "3", "--keep-raw",
                   "--scanimage", str(fake_scanimage)])
    assert rc == 0
    assert sorted(p.name for p in out.glob("*.jpg")) == ["strip_01.jpg", "strip_03.jpg"]
    assert sorted(p.name for p in (out / "raw").glob("*.pnm")) == ["strip_01.pnm", "strip_03.pnm"]
    err = capsys.readouterr().err
    assert "frame 2: FAILED" in err and "8 bit" in err   # 16 bit refused -> 8 bit


def test_scan_without_scanimage(tmp_path):
    assert cli.main(["scan", str(tmp_path), "--frames", "1",
                     "--scanimage", str(tmp_path / "missing")]) == 1
