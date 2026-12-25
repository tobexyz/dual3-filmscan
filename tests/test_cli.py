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


def _read_tiff16(path):
    """Minimal reader for what write_tiff16 produces."""
    import struct
    b = path.read_bytes()
    assert b[:4] == b"II*\x00"
    (ifd,) = struct.unpack_from("<I", b, 4)
    (n,) = struct.unpack_from("<H", b, ifd)
    tags = {}
    for i in range(n):
        tag, typ, cnt, val = struct.unpack_from("<HHII", b, ifd + 2 + 12 * i)
        tags[tag] = (typ, cnt, val)
    w, h = tags[256][2], tags[257][2]
    spp, off = tags[277][2], tags[273][2]
    a = np.frombuffer(b, "<u2", count=w * h * spp, offset=off)
    return tags, a.reshape(h, w, spp) if spp == 3 else a.reshape(h, w)


def test_tiff16_output(neg_frames, tmp_path):
    out = tmp_path / "o"
    assert cli.main(["scan", str(out), "--tiff16", "--from-pnm", str(neg_frames[0])]) == 0
    tags, a = _read_tiff16(out / "strip_01.tif")
    assert a.shape == (96, 64, 3) and a.dtype == np.dtype("<u2")
    assert a.max() > 255                      # real 16 bit values
    assert tags[259][2] == 1 and tags[262][2] == 2
    jpg = np.asarray(Image.open(out / "strip_01.jpg")).astype(int)
    assert np.abs(a.astype(int) // 257 - jpg).mean() < 3   # same picture


def test_tiff16_grey(neg_frames, tmp_path):
    out = tmp_path / "o"
    cli.main(["scan", str(out), "--film", "bw-neg", "--tiff16", "--from-pnm", str(neg_frames[0])])
    tags, a = _read_tiff16(out / "strip_01.tif")
    assert a.shape == (96, 64) and tags[262][2] == 1


def test_default_jpeg_quality_is_95():
    assert cli.build_parser().parse_args(["scan", "x"]).quality == 95


def test_scanimage_and_device_from_environment(monkeypatch):
    monkeypatch.setenv("FILMSCAN_SCANIMAGE", "/opt/sane/bin/scanimage")
    monkeypatch.setenv("FILMSCAN_DEVICE", "avision:libusb:001:030")
    a = cli.build_parser().parse_args(["scan", "out"])
    assert a.scanimage == "/opt/sane/bin/scanimage" and a.device == "avision:libusb:001:030"
    a = cli.build_parser().parse_args(["scan", "out", "--device", "x"])
    assert a.device == "x"
