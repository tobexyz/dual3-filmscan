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
    rc = cli.main(["scan", str(tmp_path / "o"), "--film", "slide", "--rotate", "0",
                   "--from-pnm", str(p)])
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
    cmd = build_command(ScanSettings(device="avision:libusb:001:004"), 3, 8)
    assert cmd == ["scanimage", "-d", "avision:libusb:001:004", "--format=pnm",
                   "--mode", "Color", "--resolution", "2820", "--frame", "3"]
    cmd = build_command(ScanSettings(autofocus=True, focus=-24), 1, 16)
    assert "--autofocus=yes" in cmd
    assert cmd[cmd.index("--focus") + 1] == "-24" and "16bit Color" in cmd


def test_dry_run_prints_commands(capsys, tmp_path):
    assert cli.main(["scan", str(tmp_path), "--frames", "2", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert out.count("scanimage") == 2 and "--frame 2" in out


FAKE_OPTIONS = textwrap.dedent("""\
    # A scanimage that knows exactly the option set of the avision Dual III
    # backend (no --depth!) and prints backend debug noise when asked to.
    import os, sys
    a = sys.argv[1:]
    if a == ["-L"]:
        sys.stdout.write(os.environ.get("FAKE_L", ""))
        sys.exit(0)
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "argv.log"), "a") as lg:
        lg.write(" ".join(a) + "\\n")
    modes = ["Color", "16bit Color"]
    i = 0
    seen = {}
    while i < len(a):
        o = a[i]
        if o == "-d":
            seen["device"] = a[i + 1]; i += 2
        elif o == "--format=pnm" or o == "--autofocus=yes":
            seen[o] = True; i += 1
        elif o in ("--mode", "--resolution", "--frame", "--focus", "-l", "-t", "-x", "-y"):
            seen[o] = a[i + 1]; i += 2
        else:
            sys.stderr.write("%s: unrecognized option '%s'\\n" % (sys.argv[0], o)); sys.exit(1)
    if os.environ.get("SANE_DEBUG_AVISION"):
        for n in range(300):
            sys.stderr.write("[15:14:35.568784] [avision] debug line %d\\n" % n)
    if seen.get("--mode") not in modes:
        sys.stderr.write("scanimage: unknown value '%s' for --mode\\n" % seen.get("--mode")); sys.exit(1)
    """)


@pytest.fixture
def fake_scanimage(tmp_path):
    """A strict scanimage stand-in: unknown options are an error; frame 2
    fails; otherwise it writes a PNM (8 bit for Color, 16 bit otherwise)."""
    neg = tmp_path / "frame.pnm"
    write_pnm(neg, (scene_to_negative(make_scene()) * 255).astype(np.uint8)[:, :, :])
    script = tmp_path / "scanimage"
    script.write_text(f"#!{sys.executable}\n" + FAKE_OPTIONS + textwrap.dedent(f"""\
        if seen["--frame"] == "2":
            sys.stderr.write("scanimage: frame 2 is not available\\n"); sys.exit(1)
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
    assert "frame 2: FAILED" in err and "frame 2 is not available" in err
    assert "unrecognized option" not in err


def test_scan_error_is_short_and_debug_env_is_dropped(fake_scanimage, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SANE_DEBUG_AVISION", "7")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    cli.main(["scan", str(tmp_path / "o"), "--frames", "2", "--retries", "0",
              "--scanimage", str(fake_scanimage)])
    err = capsys.readouterr().err
    assert err.count("debug line") <= 8 and "frame 2 is not available" in err   # only the tail is shown
    assert "scanimage exited with code 1" in err
    assert "debug line 299" in (tmp_path / "cache" / "filmscan" / "last-scan.log").read_text()
    assert (tmp_path / "cache" / "filmscan" / "last-scan.log").is_file()


def test_last_error_skips_debug_lines():
    from filmscan.scan import last_error
    text = "[15:14:35.5] [avision] x\nscanimage: unrecognized option '--depth'\n[15:14:36.1] [avision] y\n"
    assert last_error(text) == "scanimage: unrecognized option '--depth'"


def test_depth_falls_back_to_8bit_mode(tmp_path):
    from filmscan.scan import ScanError, ScanSettings, scan_frame
    only8 = tmp_path / "scanimage"
    only8.write_text(f"#!{sys.executable}\n" + FAKE_OPTIONS.replace(
        'modes = ["Color", "16bit Color"]', 'modes = ["Color"]') + 'sys.stdout.write("P5\\n1 1\\n255\\n\\x00")\n')
    only8.chmod(only8.stat().st_mode | stat.S_IEXEC)
    out = tmp_path / "f.pnm"
    assert scan_frame(ScanSettings(scanimage=str(only8)), 1, out) == 8
    with pytest.raises(ScanError, match="unknown value"):
        scan_frame(ScanSettings(scanimage=str(only8), depth="16"), 1, out)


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


LIST = ("device `net:host:avision:libusb:001:002' is a Network scanner\n"
        "device `avision:libusb:001:007' is a HP ScanJet 5300\n"
        "device `avision:libusb:001:031' is a MINOLTA FS-V3 film scanner\n")


def test_pick_device():
    from filmscan.scan import parse_device_list, pick_device
    assert pick_device(parse_device_list(LIST)) == "avision:libusb:001:031"
    only_hp = parse_device_list(LIST.splitlines()[1] + "\n")
    assert pick_device(only_hp) == "avision:libusb:001:007"   # fallback: first avision
    assert pick_device(parse_device_list("no scanners\n")) is None
    assert pick_device(parse_device_list(
        "device \u2018avision:libusb:002:003\u2019 is a Minolta Dual\n")) == "avision:libusb:002:003"


def test_scan_detects_device_each_process(fake_scanimage, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("FILMSCAN_DEVICE", raising=False)
    monkeypatch.setenv("FAKE_L", LIST)
    cli.main(["scan", str(tmp_path / "o"), "--frames", "1", "--scanimage", str(fake_scanimage)])
    assert "scanner: avision:libusb:001:031" in capsys.readouterr().err
    assert "-d avision:libusb:001:031 " in (tmp_path / "argv.log").read_text()
    # a new process after a power cycle (the number differs) detects it again
    from filmscan.scan import clear_device_cache
    clear_device_cache()
    monkeypatch.setenv("FAKE_L", LIST.replace("001:031", "001:044"))
    cli.main(["scan", str(tmp_path / "o2"), "--frames", "1", "--scanimage", str(fake_scanimage)])
    assert "-d avision:libusb:001:044 " in (tmp_path / "argv.log").read_text()


def test_device_override_skips_detection(fake_scanimage, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_L", LIST)
    cli.main(["scan", str(tmp_path / "o"), "--frames", "1", "--device", "avision:x",
              "--scanimage", str(fake_scanimage)])
    assert "-d avision:x " in (tmp_path / "argv.log").read_text()


def test_no_scanner_listed_uses_default(fake_scanimage, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("FILMSCAN_DEVICE", raising=False)
    monkeypatch.setenv("FAKE_L", "")
    cli.main(["scan", str(tmp_path / "o"), "--frames", "1", "--scanimage", str(fake_scanimage)])
    assert "no avision scanner listed" in capsys.readouterr().err
    assert "-d" not in (tmp_path / "argv.log").read_text().split()


def _jpeg(path):
    return np.asarray(Image.open(path)).astype(int)


def test_flip_mirrors_left_right(neg_frames, tmp_path):
    base = tmp_path / "a"
    cli.main(["scan", str(base), "--no-flip", "--from-pnm", *map(str, neg_frames)])
    allf = tmp_path / "b"
    cli.main(["scan", str(allf), "--flip", "--from-pnm", *map(str, neg_frames)])
    one = tmp_path / "c"
    cli.main(["scan", str(one), "--no-flip", "--flip-frame", "2", "--from-pnm", *map(str, neg_frames)])
    for i in (1, 2, 3):
        n = f"strip_{i:02d}.jpg"
        a = _jpeg(base / n)
        assert not np.array_equal(a, a[:, ::-1])          # the test image is not symmetric
        assert np.abs(_jpeg(allf / n) - a[:, ::-1]).mean() < 4
        same = np.abs(_jpeg(one / n) - (a[:, ::-1] if i == 2 else a)).mean() < 4
        assert same, i
    # --flip with --flip-frame un-mirrors that frame
    both = tmp_path / "d"
    cli.main(["scan", str(both), "--flip", "--flip-frame", "1", "--from-pnm", *map(str, neg_frames)])
    assert np.abs(_jpeg(both / "strip_01.jpg") - _jpeg(base / "strip_01.jpg")).mean() < 2


def test_flip_is_off_by_default(neg_frames, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    cli.main(["scan", str(a), "--from-pnm", *map(str, neg_frames)])
    cli.main(["scan", str(b), "--no-flip", "--from-pnm", *map(str, neg_frames)])
    assert np.abs(_jpeg(a / "strip_01.jpg") - _jpeg(b / "strip_01.jpg")).mean() < 2


def _script(tmp_path, name, body):
    p = tmp_path / name
    p.write_text(f"#!{sys.executable}\nimport sys, time\n" + textwrap.dedent(body))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return p


def test_stderr_is_streamed_and_command_logged(tmp_path):
    from filmscan.scan import ScanSettings, scan_frame
    sc = _script(tmp_path, "scanimage", """
        sys.stderr.write("progress 1\\n"); sys.stderr.flush()
        sys.stdout.write("P5\\n1 1\\n255\\n\\x00")
    """)
    lines = []
    scan_frame(ScanSettings(device="d", scanimage=str(sc)), 1, tmp_path / "o.pnm", lines.append)
    assert lines[0].startswith("$ ") and "--mode Color" in lines[0] and "-d d" in lines[0]
    assert "progress 1" in lines


def test_hanging_scanimage_is_killed_with_clear_error(tmp_path):
    import time
    from filmscan.scan import ScanError, ScanSettings, scan_frame
    sc = _script(tmp_path, "scanimage", """
        sys.stderr.write("[scanimage] waiting\\n"); sys.stderr.flush()
        time.sleep(60)
    """)
    t = time.monotonic()
    with pytest.raises(ScanError, match="timed out after 1 s"):
        scan_frame(ScanSettings(scanimage=str(sc), timeout=1), 1, tmp_path / "o.pnm")
    assert time.monotonic() - t < 10
    with pytest.raises(ScanError, match="cancelled"):
        scan_frame(ScanSettings(scanimage=str(sc)), 1, tmp_path / "o.pnm", cancelled=lambda: True)


def test_backend_calibration_via_help(tmp_path, monkeypatch):
    from filmscan.scan import ScanError, backend_calibrate
    monkeypatch.setenv("FILMSCAN_SCAN_DEBUG", "0")
    ok = _script(tmp_path, "ok", 'sys.stdout.write("usage")\n')
    lines = []
    backend_calibrate(str(ok), "avision:x", log=lines.append)
    assert lines[0] == f"$ {ok} -d avision:x --help" and "exited with code 0" in lines[1]
    held = _script(tmp_path, "held", """
        sys.stderr.write("dual3_calibrate: a film holder is inserted: calibration skipped\\n")
    """)
    with pytest.raises(ScanError, match="holder is still inserted"):
        backend_calibrate(str(held), None)
    bad = _script(tmp_path, "bad", 'sys.stderr.write("Error during device I/O\\n"); sys.exit(1)\n')
    with pytest.raises(ScanError, match="device I/O"):
        backend_calibrate(str(bad), None)


def test_defaults_are_the_plain_command_line(tmp_path, capsys):
    cli.main(["scan", str(tmp_path), "--frames", "1", "--dry-run"])
    out = capsys.readouterr().out.strip()
    assert out.startswith('scanimage --format=pnm --mode 16bit Color --resolution 2820 --frame 1')
    assert "--autofocus=yes" in out and "--focus" not in out
    cli.main(["scan", str(tmp_path), "--frames", "1", "--dry-run", "--no-autofocus",
              "--focus", "5", "--depth", "8"])
    out = capsys.readouterr().out
    assert "--mode Color" in out and "autofocus" not in out and "--focus 5" in out


def test_gui_scan_args_defaults():
    from filmscan.guicommon import scan_args
    a = scan_args("Colour negative", "6", 95, "strip")
    assert "--autofocus" in a and a[a.index("--depth") + 1] == "16" and "--flip" not in a
    assert "--autofocus-each-frame" not in a
    a = scan_args("Colour negative", "6", 95, "strip", autofocus=False, sixteen_bit=False,
                  focus="-24", resolution="600")
    assert "--no-autofocus" in a and a[a.index("--depth") + 1] == "8"
    assert a[a.index("--focus") + 1] == "-24" and a[a.index("--resolution") + 1] == "600"
    a = scan_args("Colour negative", "6", 95, "strip", autofocus_each=True)
    assert "--autofocus-each-frame" in a


def test_busy_scanner_is_retried_with_growing_waits(tmp_path, monkeypatch, capsys):
    waits = []
    monkeypatch.setattr(cli, "sleep_cancellable", lambda s, c=lambda: False: waits.append(s))
    monkeypatch.delenv("FILMSCAN_DEVICE", raising=False)
    monkeypatch.setenv("FAKE_L", LIST)
    cnt = tmp_path / "count"
    neg = tmp_path / "frame.pnm"
    write_pnm(neg, (scene_to_negative(make_scene()) * 255).astype(np.uint8))
    sc = _script(tmp_path, "scanimage", f"""
        import os
        if sys.argv[1:] == ["-L"]:
            sys.stdout.write(os.environ["FAKE_L"]); sys.exit(0)
        n = int(open({str(cnt)!r}).read()) if os.path.exists({str(cnt)!r}) else 0
        open({str(cnt)!r}, "w").write(str(n + 1))
        if n < 2:
            sys.stderr.write("scanimage: Device busy\\\\n")
            sys.exit(1)
        sys.stdout.buffer.write(open({str(neg)!r}, "rb").read())
    """)
    rc = cli.main(["scan", str(tmp_path / "o"), "--frames", "2", "--scanimage", str(sc)])
    err = capsys.readouterr().err
    assert rc == 0 and len(list((tmp_path / "o").glob("*.jpg"))) == 2
    assert err.count("scanner busy") == 2
    assert waits == [5.0, 10.0, 10.0]     # two retry waits of frame 1, then the pause before frame 2
    assert err.count("retry 1/4") == 1 and err.count("retry 2/4") == 1


def test_retries_give_up_and_timeouts_are_not_retried(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_L", LIST)
    sc = _script(tmp_path, "scanimage", """
        import os
        if sys.argv[1:] == ["-L"]:
            sys.stdout.write(os.environ["FAKE_L"]); sys.exit(0)
        sys.stderr.write("scanimage: Device busy\\\\n"); sys.exit(1)
    """)
    rc = cli.main(["scan", str(tmp_path / "o"), "--frames", "1", "--retries", "2",
                   "--scanimage", str(sc)])
    err = capsys.readouterr().err
    assert rc == 1 and err.count("scanner busy") == 2 and "FAILED, skipped" in err
    assert cli.RETRYABLE.search("scanimage timed out after 1 s (killed)") is None


def test_16bit_scan_end_to_end(neg_frames, tmp_path, monkeypatch):
    """--depth 16: scanimage gets --mode '16bit Color', its 16 bit PNM is read,
    the result is saved as 8 bit JPEG and 16 bit TIFF."""
    monkeypatch.setattr(cli, "sleep_cancellable", lambda *a, **k: None)
    log = tmp_path / "argv.log"
    sc = _script(tmp_path, "scanimage", f"""
        a = sys.argv[1:]
        open({str(log)!r}, "a").write(" ".join(a) + "\\\\n")
        mode = a[a.index("--mode") + 1]
        src = {str(neg_frames[0])!r} if mode == "16bit Color" else None
        if src is None:
            sys.stderr.write("8 bit requested\\\\n"); sys.exit(1)
        sys.stdout.buffer.write(open(src, "rb").read())
    """)
    out = tmp_path / "o"
    rc = cli.main(["scan", str(out), "--frames", "1", "--depth", "16", "--tiff16",
                   "--scanimage", str(sc), "--device", "d"])
    assert rc == 0
    assert '--mode 16bit Color' in log.read_text()
    tags, a = _read_tiff16(out / "strip_01.tif")
    assert a.dtype == np.dtype("<u2") and a.max() > 255
    assert Image.open(out / "strip_01.jpg").mode == "RGB"


def test_gui_16bit_checkbox_gives_16bit_tiff_args():
    from filmscan.guicommon import scan_args
    a = scan_args("Colour negative", "1", 95, "s", tiff16=True, sixteen_bit=True)
    parsed = cli.build_parser().parse_args(["scan", "x", *a])
    assert parsed.depth == "16" and parsed.tiff16


def test_scanimage_L_runs_once_and_is_cached(tmp_path, monkeypatch):
    from filmscan import scan
    cnt = tmp_path / "L.count"
    sc = _script(tmp_path, "scanimage", f"""
        open({str(cnt)!r}, "a").write("x")
        sys.stdout.write("device `avision:libusb:001:031' is a MINOLTA FS-V3\\n")
    """)
    assert scan.detect_device(str(sc)) == "avision:libusb:001:031"
    assert scan.detect_device(str(sc)) == "avision:libusb:001:031"
    assert cnt.read_text() == "x"                       # second call: from the cache
    scan.detect_device(str(sc), refresh=True)
    assert cnt.read_text() == "xx"
    scan.clear_device_cache()
    scan.detect_device(str(sc))
    assert cnt.read_text() == "xxx"


def test_busy_retry_does_not_ask_scanimage_L_again(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("FILMSCAN_DEVICE", raising=False)
    Lcnt, cnt = tmp_path / "L", tmp_path / "n"
    neg = tmp_path / "frame.pnm"
    write_pnm(neg, (scene_to_negative(make_scene()) * 255).astype(np.uint8))
    sc = _script(tmp_path, "scanimage", f"""
        import os
        if sys.argv[1:] == ["-L"]:
            open({str(Lcnt)!r}, "a").write("x")
            sys.stdout.write("device `avision:libusb:001:031' is a MINOLTA FS-V3\\n"); sys.exit(0)
        n = int(open({str(cnt)!r}).read()) if os.path.exists({str(cnt)!r}) else 0
        open({str(cnt)!r}, "w").write(str(n + 1))
        if n < 2:
            sys.stderr.write("scanimage: Device busy\\n"); sys.exit(1)
        sys.stdout.buffer.write(open({str(neg)!r}, "rb").read())
    """)
    assert cli.main(["scan", str(tmp_path / "o"), "--frames", "1", "--scanimage", str(sc)]) == 0
    assert Lcnt.read_text() == "x"            # once at the start, not after the busy errors


def test_scan_runs_with_backend_debug_and_files_not_pipes(tmp_path, monkeypatch):
    """The scan subprocess gets SANE_DEBUG_AVISION=5 (reader timestamps in the
    log), and stdout/stderr are plain files like in `cmd > f 2> g`."""
    from filmscan.scan import ScanSettings, scan_frame
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "c"))
    sc = _script(tmp_path, "scanimage", """
        import os
        sys.stderr.write("dbg=" + os.environ.get("SANE_DEBUG_AVISION", "none") + "\\n")
        import stat
        sys.stderr.write("stdout_is_file=%s stderr_is_file=%s\\n" % (
            stat.S_ISREG(os.fstat(1).st_mode), stat.S_ISREG(os.fstat(2).st_mode)))
        sys.stdout.write("P5\\n1 1\\n255\\n\\x00")
    """)
    lines = []
    scan_frame(ScanSettings(scanimage=str(sc)), 1, tmp_path / "o.pnm", lines.append)
    assert "dbg=5" in lines and "stdout_is_file=True stderr_is_file=True" in lines
    monkeypatch.setenv("FILMSCAN_SCAN_DEBUG", "0")
    lines.clear()
    scan_frame(ScanSettings(scanimage=str(sc)), 1, tmp_path / "o.pnm", lines.append)
    assert "dbg=none" in lines


def test_io_error_stops_the_strip_without_retry(tmp_path, monkeypatch, capsys):
    from filmscan.scan import NOT_RESPONDING_HELP
    waits = []
    monkeypatch.setattr(cli, "sleep_cancellable", lambda s, c=lambda: False: waits.append(s))
    monkeypatch.setenv("FAKE_L", LIST)
    neg = tmp_path / "frame.pnm"
    write_pnm(neg, (scene_to_negative(make_scene()) * 255).astype(np.uint8))
    cnt = tmp_path / "n"
    sc = _script(tmp_path, "scanimage", f"""
        import os
        if sys.argv[1:] == ["-L"]:
            sys.stdout.write(os.environ["FAKE_L"]); sys.exit(0)
        n = int(open({str(cnt)!r}).read()) if os.path.exists({str(cnt)!r}) else 0
        open({str(cnt)!r}, "w").write(str(n + 1))
        if n >= 1:      # frame 2 and later: the unit stops answering
            sys.stderr.write("scanimage: open of device x failed: Error during device I/O\\\\n"); sys.exit(1)
        sys.stdout.buffer.write(open({str(neg)!r}, "rb").read())
    """)
    rc = cli.main(["scan", str(tmp_path / "o"), "--frames", "4", "--scanimage", str(sc)])
    err = capsys.readouterr().err
    assert rc == 0                                   # frame 1 is kept and developed
    assert [p.name for p in (tmp_path / "o").glob("*.jpg")] == ["strip_01.jpg"]
    assert cnt.read_text() == "2"                    # no retry, frames 3 and 4 not even tried
    assert waits == [10.0]                           # only the normal pause before frame 2
    assert NOT_RESPONDING_HELP in err and "scanner busy" not in err


def test_io_error_on_the_first_frame_is_an_error_with_instructions(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_L", LIST)
    sc = _script(tmp_path, "scanimage", """
        import os
        if sys.argv[1:] == ["-L"]:
            sys.stdout.write(os.environ["FAKE_L"]); sys.exit(0)
        sys.stderr.write("scanimage: open of device x failed: Error during device I/O\\\\n"); sys.exit(1)
    """)
    rc = cli.main(["scan", str(tmp_path / "o"), "--frames", "2", "--scanimage", str(sc)])
    err = capsys.readouterr().err
    assert rc == 1 and "Scanner not responding: switch it off, wait 45 s" in err
    assert "retry" not in err
    from filmscan.session import Session
    ses = Session()
    with pytest.raises(Exception, match="Scanner not responding"):
        ses.acquire(["--frames", "2", "--scanimage", str(sc)])
    ses.close()


def test_calibration_must_really_run(tmp_path):
    from filmscan.scan import ScanError, backend_calibrate
    did = _script(tmp_path, "did", 'sys.stderr.write("[20:00:00.1] [avision] sane_open: early calibration for film scanner.\\n")\n')
    backend_calibrate(str(did), "d")
    nothing = _script(tmp_path, "nothing", 'sys.stdout.write("usage")\n')
    with pytest.raises(ScanError, match="did not run"):
        backend_calibrate(str(nothing), "d")


def test_start_sequence_asks_calibrates_waits_then_scans(tmp_path, monkeypatch, capsys):
    """filmscan scan --calibrate = the proven hand sequence: holder out, scanimage --help,
    holder in, settle, scan."""
    events = []
    monkeypatch.setattr(cli, "sleep_cancellable", lambda s, c=lambda: False: events.append(("wait", s)))
    monkeypatch.setattr("builtins.input", lambda prompt="": events.append(("ask", prompt.split(",")[0])) or "")
    monkeypatch.setenv("FAKE_L", LIST)
    monkeypatch.delenv("FILMSCAN_DEVICE", raising=False)
    neg = tmp_path / "frame.pnm"
    write_pnm(neg, (scene_to_negative(make_scene()) * 255).astype(np.uint8))
    sc = _script(tmp_path, "scanimage", f"""
        import os
        a = sys.argv[1:]
        open({str(tmp_path / "calls.log")!r}, "a").write(" ".join(a) + "\\n")
        if a == ["-L"]:
            sys.stdout.write(os.environ["FAKE_L"]); sys.exit(0)
        if a[-1] == "--help":
            sys.stderr.write("[20:00:00.1] [avision] sane_open: early calibration for film scanner.\\n"); sys.exit(0)
        sys.stdout.buffer.write(open({str(neg)!r}, "rb").read())
    """)
    rc = cli.main(["scan", str(tmp_path / "o"), "--frames", "1", "--calibrate", "--settle", "7",
                   "--scanimage", str(sc)])
    assert rc == 0
    calls = (tmp_path / "calls.log").read_text().splitlines()
    assert calls[0] == "-L" and calls[1].endswith("--help") and "--frame 1" in calls[2]
    assert [e[0] for e in events] == ["ask", "ask", "wait"] and events[2] == ("wait", 7.0)
    assert events[0][1].startswith("Take the film holder OUT")


def test_scan_without_calibrate_prints_a_reminder(tmp_path, capsys):
    cli.main(["scan", str(tmp_path / "o"), "--frames", "1", "--scanimage", str(tmp_path / "missing")])
    assert "use --calibrate" in capsys.readouterr().err


def _counting_scanner(tmp_path, body):
    """A scanimage whose scan calls are counted (device names are logged in `scans`);
    `body` (plain python, column 0) runs per scan call and may exit."""
    cnt = tmp_path / "scans"
    neg = tmp_path / "frame.pnm"
    write_pnm(neg, (scene_to_negative(make_scene()) * 255).astype(np.uint8))
    head = (
        "import os\n"
        "a = sys.argv[1:]\n"
        "if a == ['-L']:\n"
        f"    open({str(tmp_path / 'L')!r}, 'a').write('x')\n"
        "    sys.stdout.write(os.environ['FAKE_L']); sys.exit(0)\n"
        f"open({str(cnt)!r}, 'a').write(a[a.index('-d') + 1] + ' ')\n")
    tail = f"sys.stdout.buffer.write(open({str(neg)!r}, 'rb').read())\n"
    p = tmp_path / "scanimage"
    p.write_text(f"#!{sys.executable}\nimport sys, time\n" + head + textwrap.dedent(body) + tail)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return p, cnt


def test_open_failure_with_unchanged_device_stops_the_strip(tmp_path, monkeypatch, capsys):
    from filmscan.scan import NOT_RESPONDING_HELP
    monkeypatch.setenv("FAKE_L", LIST)
    monkeypatch.delenv("FILMSCAN_DEVICE", raising=False)
    sc, cnt = _counting_scanner(tmp_path, '''
        sys.stderr.write("scanimage: open of device avision:libusb:001:031 failed: Invalid argument\\\\n"); sys.exit(1)
    ''')
    rc = cli.main(["scan", str(tmp_path / "o"), "--frames", "4", "--scanimage", str(sc)])
    err = capsys.readouterr().err
    assert rc == 1 and NOT_RESPONDING_HELP in err
    assert len(cnt.read_text().split()) == 1           # one attempt, frames 2-4 never tried
    assert (tmp_path / "L").read_text() == "xx"        # start + one re-check of the device name


def test_stale_device_name_is_replaced_once_and_the_scan_goes_on(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_L", LIST)
    monkeypatch.delenv("FILMSCAN_DEVICE", raising=False)
    sc, cnt = _counting_scanner(tmp_path, '''
        if a[a.index("-d") + 1] == "avision:libusb:001:031":
            sys.stderr.write("scanimage: open of device avision:libusb:001:031 failed: Invalid argument\\\\n"); sys.exit(1)
    ''')
    # the first -L answer is replaced by a new one after the unit was power cycled
    state = {"n": 0}
    real = cli.detect_device

    def fake_detect(scanimage, timeout=120.0, refresh=False, log=lambda m: None):
        state["n"] += 1
        return "avision:libusb:001:031" if state["n"] == 1 else "avision:libusb:001:090"

    monkeypatch.setattr(cli, "detect_device", fake_detect)
    rc = cli.main(["scan", str(tmp_path / "o"), "--frames", "2", "--scanimage", str(sc)])
    assert rc == 0
    assert cnt.read_text().split() == ["avision:libusb:001:031", "avision:libusb:001:090",
                                       "avision:libusb:001:090"]


def test_backend_message_scanner_not_responding_stops_the_strip(tmp_path, monkeypatch, capsys):
    from filmscan.scan import NOT_RESPONDING_HELP
    monkeypatch.setenv("FAKE_L", LIST)
    monkeypatch.delenv("FILMSCAN_DEVICE", raising=False)
    sc, cnt = _counting_scanner(tmp_path, '''
        sys.stderr.write("[21:40:18.4] [avision] scanner not responding\\\\nscanimage: sane_read: weird\\\\n"); sys.exit(1)
    ''')
    rc = cli.main(["scan", str(tmp_path / "o"), "--frames", "3", "--scanimage", str(sc)])
    assert rc == 1 and NOT_RESPONDING_HELP in capsys.readouterr().err
    assert len(cnt.read_text().split()) == 1


def _ping_counter(tmp_path):
    log = tmp_path / "pings"
    sc = _script(tmp_path, "scanimage", f"""
        open({str(log)!r}, "a").write(" ".join(sys.argv[1:]) + "\\n")
    """)
    return sc, log


def test_keepalive_pings_until_stopped_and_never_after(tmp_path):
    import time
    from filmscan.scan import KeepAlive
    sc, log = _ping_counter(tmp_path)
    ka = KeepAlive(str(sc), "avision:libusb:001:031", interval=0.2).start()
    time.sleep(1.1)
    ka.stop()
    n = len(log.read_text().splitlines())
    assert 3 <= n <= 6 and all(l == "-d avision:libusb:001:031 --help" for l in log.read_text().splitlines())
    time.sleep(0.6)
    assert len(log.read_text().splitlines()) == n           # nothing after stop()


def test_keepalive_without_device_does_nothing_and_has_a_time_limit(tmp_path):
    import time
    from filmscan.scan import KeepAlive
    sc, log = _ping_counter(tmp_path)
    with KeepAlive(str(sc), None, interval=0.05) as ka:
        time.sleep(0.3)
    assert ka._thread is None and not log.exists()
    lines = []
    ka = KeepAlive(str(sc), "d", interval=0.1, max_seconds=0.35, log=lines.append).start()
    time.sleep(0.9)
    assert any("time limit" in m for m in lines)
    n = len(log.read_text().splitlines())
    time.sleep(0.4)
    ka.stop()
    assert len(log.read_text().splitlines()) == n


def test_keepalive_stop_waits_for_a_ping_in_flight(tmp_path):
    import time
    from filmscan.scan import KeepAlive
    log = tmp_path / "t"
    sc = _script(tmp_path, "scanimage", f"""
        open({str(log)!r}, "a").write("start ")
        time.sleep(0.6)
        open({str(log)!r}, "a").write("end ")
    """)
    ka = KeepAlive(str(sc), "d", interval=0.1).start()
    time.sleep(0.4)           # a ping is running now
    ka.stop()
    assert log.read_text().endswith("end ")          # stop() returned only after it finished
    assert log.read_text().count("start") == log.read_text().count("end")


def test_start_sequence_pings_only_after_the_holder_is_in(tmp_path, monkeypatch):
    import time
    from filmscan import scan
    monkeypatch.setattr(scan, "KEEPALIVE_INTERVAL", 0.1)
    monkeypatch.setattr(cli, "sleep_cancellable", lambda s, c=lambda: False: time.sleep(s))
    monkeypatch.setenv("FAKE_L", LIST)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("FILMSCAN_DEVICE", raising=False)
    calls = tmp_path / "calls"
    sc = _script(tmp_path, "scanimage", f"""
        import os
        a = sys.argv[1:]
        open({str(calls)!r}, "a").write(" ".join(a) + "\\n")
        if a == ["-L"]:
            sys.stdout.write(os.environ["FAKE_L"])
        elif a[-1] == "--help":
            sys.stderr.write("[20:00:00.1] [avision] sane_open: early calibration for film scanner.\\n")
    """)
    asked = []

    def ask(prompt):
        asked.append(prompt)
        with open(calls, "a") as fh:
            fh.write(f"ASK{len(asked)}\n")
        time.sleep(0.4)              # the holder is OUT / the user is busy: no pings meanwhile

    args = cli.build_parser().parse_args(["scan", str(tmp_path / "o"), "--scanimage", str(sc),
                                          "--settle", "0.7"])
    cli.start_sequence(args, lambda m: None, ask)
    lines = calls.read_text().splitlines()
    second_ask = lines.index("ASK2")
    assert lines[:4] == ["ASK1", "-L", "-d avision:libusb:001:031 --help", "ASK2"]  # holder out, calibrate, holder in
    pings = lines[second_ask + 1:]
    assert len(pings) >= 3 and all(l.endswith("--help") for l in pings)       # pings while settling
    n = len(lines)
    time.sleep(0.4)
    assert len(calls.read_text().splitlines()) == n                           # none after the sequence
    act = (tmp_path / "cache" / "filmscan" / "activity.log").read_text()
    assert act.count("ping 1 start") == 1 and "ping 1 end: exit 0" in act


def test_activity_log_shows_that_runs_never_overlap(tmp_path, monkeypatch):
    """Every scanimage run and ping is logged with start and end: check the pairs nest strictly."""
    import re, time
    from filmscan import scan
    monkeypatch.setattr(scan, "KEEPALIVE_INTERVAL", 0.05)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    sc = _script(tmp_path, "scanimage", "time.sleep(0.15)\nsys.stdout.write('P5\\n1 1\\n255\\n\\x00')\n")
    with scan.KeepAlive(str(sc), "d"):
        time.sleep(0.5)
    scan.scan_frame(scan.ScanSettings(scanimage=str(sc)), 1, tmp_path / "o.pnm")
    open_runs = 0
    for line in (tmp_path / "cache" / "filmscan" / "activity.log").read_text().splitlines():
        if re.search(r"start|run start", line):
            open_runs += 1
        elif re.search(r" end|run end", line):
            open_runs -= 1
        assert 0 <= open_runs <= 1, line
    assert open_runs == 0


def test_autofocus_runs_once_and_its_focus_is_reused(tmp_path, monkeypatch, capsys):
    calls = tmp_path / "calls"
    sc = _script(tmp_path, "scanimage", f"""\
        a = sys.argv[1:]
        if a == ["-L"]:
            print("device `avision:libusb:001:031' is a MINOLTA FS-V3"); sys.exit(0)
        open({str(calls)!r}, "a").write(" ".join(a) + "\\n")
        if "--autofocus=yes" in a:
            sys.stderr.write("[20:00:00.1] [avision] dual3_autofocus: sharpest line 5, focus -24 (x)\\n")
        sys.stdout.buffer.write(b"P6\\n2 2\\n255\\n" + bytes(12))
        """)
    base = ["scan", str(tmp_path / "o"), "--frames", "3", "--scanimage", str(sc),
            "--pause", "0", "--keep-raw"]
    cli.main(base)
    lines = calls.read_text().splitlines()
    assert "--autofocus=yes" in lines[0] and "--focus" not in lines[0]
    assert all("--autofocus" not in l and "--focus -24" in l for l in lines[1:])
    calls.unlink()
    cli.main(base[:2] + ["--name", "again"] + base[2:] + ["--autofocus-each-frame"])
    assert all("--autofocus=yes" in l for l in calls.read_text().splitlines())


def test_frame_scope_writes_final_jpegs_without_a_second_pass(tmp_path, capsys):
    sc = _script(tmp_path, "scanimage", """\
        a = sys.argv[1:]
        if a == ["-L"]:
            print("device `avision:libusb:001:031' is a MINOLTA FS-V3"); sys.exit(0)
        sys.stdout.buffer.write(b"P6\\n16 16\\n255\\n" + bytes(range(256)) * 3)
        """)
    cli.main(["scan", str(tmp_path / "o"), "--frames", "2", "--scanimage", str(sc),
              "--pause", "0"])
    err = capsys.readouterr().err
    assert err.count("film base") == 2 and "done: 2 JPEG" in err
    assert sorted(p.name for p in (tmp_path / "o").glob("*.jpg")) == ["strip_01.jpg", "strip_02.jpg"]


def test_headroom_and_exposure_darken_the_picture(neg_frames, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    cli.main(["scan", str(a), "--headroom", "0", "--from-pnm", *map(str, neg_frames)])
    cli.main(["scan", str(b), "--headroom", "0.3", "--exposure", "-0.5", "--from-pnm",
              *map(str, neg_frames)])
    assert _jpeg(b / "strip_01.jpg").mean() < _jpeg(a / "strip_01.jpg").mean() - 5


def test_remove_dust_only_touches_specks():
    from filmscan.imaging import remove_dust
    rng = np.random.default_rng(1)
    x = (0.4 + rng.normal(0, 0.01, (200, 300, 3))).astype(np.float32)
    x[50:54, 60:64] = 1.0            # dust speck
    x[100:180, 200:201] = 0.95       # hair / scratch
    y = remove_dust(x, 0.5)
    assert abs(y[52, 62] - 0.4).max() < 0.05 and abs(y[140, 200] - 0.4).max() < 0.05
    assert (y != x).mean() < 0.01 and np.array_equal(remove_dust(x, 0.0), x)


def test_dust_option_cleans_the_jpeg(neg_frames, tmp_path):
    from PIL import Image
    from filmscan.pnm import read_pnm, write_pnm
    raw = read_pnm(neg_frames[0]).copy()
    raw[40:44, 30:34] = 0                 # a dark raw speck = bright dust on the positive
    p = tmp_path / "dusty.pnm"
    write_pnm(p, raw)
    a, b = tmp_path / "a", tmp_path / "b"
    cli.main(["scan", str(a), "--from-pnm", str(p)])
    cli.main(["scan", str(b), "--dust", "0.7", "--from-pnm", str(p)])
    ja, jb = _jpeg(a / "strip_01.jpg"), _jpeg(b / "strip_01.jpg")
    assert not np.array_equal(ja, jb)


def test_failed_strip_lists_the_frames_still_to_scan(tmp_path, capsys):
    sc = _script(tmp_path, "scanimage", """\
        a = sys.argv[1:]
        if a == ["-L"]:
            print("device `avision:libusb:001:031' is a MINOLTA FS-V3"); sys.exit(0)
        if "--frame" in a and a[a.index("--frame") + 1] == "3":
            sys.stderr.write("scanimage: sane_start: Error during device I/O\\n"); sys.exit(9)
        sys.stdout.buffer.write(b"P6\\n16 16\\n255\\n" + bytes(range(256)) * 3)
        """)
    from filmscan.session import Session
    s = Session()
    s.acquire(["--frames", "5", "--scanimage", str(sc), "--pause", "0"], outdir=tmp_path / "o")
    assert [n for n, _ in s.inputs] == [1, 2]
    assert s.unscanned == [3, 4, 5] and "3-5" in s.problems[0]
    assert cli.format_frames([1, 2, 3, 5, 7, 8]) == "1-3,5,7-8"
    s.close()


def _dusty(neg_frames, tmp_path):
    from filmscan.pnm import read_pnm, write_pnm
    raw = read_pnm(neg_frames[0]).copy()
    h, w = raw.shape[:2]
    raw[h // 2:h // 2 + 14, w // 2:w // 2 + 14] = 0     # 14 px raw speck = bright dust
    p = tmp_path / "dusty.pnm"
    write_pnm(p, raw)
    return p


def test_dust_removal_reaches_saved_jpeg_and_tiff(neg_frames, tmp_path):
    p = _dusty(neg_frames, tmp_path)
    a, b = tmp_path / "a", tmp_path / "b"
    cli.main(["scan", str(a), "--tiff16", "--from-pnm", str(p)])
    cli.main(["scan", str(b), "--tiff16", "--dust", "0.7", "--from-pnm", str(p)])
    ja, jb = _jpeg(a / "strip_01.jpg"), _jpeg(b / "strip_01.jpg")
    assert (np.abs(ja - jb).max(axis=2) > 60).sum() >= 100          # the speck is gone
    assert (np.abs(ja - jb).max(axis=2) > 60).sum() < 0.05 * ja.shape[0] * ja.shape[1]
    ta, tb = _read_tiff16(a / "strip_01.tif")[1], _read_tiff16(b / "strip_01.tif")[1]
    assert (np.abs(ta.astype(int) - tb.astype(int)).max(axis=2) > 60 * 257).sum() >= 100


def test_session_save_applies_every_adjustment(neg_frames, tmp_path):
    """Every slider of the GUI (Adjust) must change the saved JPEG and TIFF."""
    from filmscan.pipeline import Adjust
    from filmscan.session import Session
    p = _dusty(neg_frames, tmp_path)
    s = Session()
    s.acquire(["--from-pnm", str(p), "--tiff16"])
    base = s.save(tmp_path / "base", "x")[0]
    for field, value in [("exposure", -1.0), ("brightness", 0.3), ("contrast", 0.5),
                         ("warmth", 0.6), ("tint", 0.6), ("headroom", 0.4), ("dust", 0.7),
                         ("crop_l", 0.2), ("crop_b", 0.2)]:
        s.set_adjust(1, Adjust(**{field: value}))
        out = s.save(tmp_path / field, "x")[0]
        assert not np.array_equal(_jpeg(out), _jpeg(base)) or _jpeg(out).shape != _jpeg(base).shape, field
        assert (tmp_path / field / "x_01.tif").exists()
    s.close()


def test_default_orientation_is_rotated_180_and_mirror_is_independent(neg_frames, tmp_path):
    out = {}
    for name, extra in [("default", []), ("rot0", ["--rotate", "0"]),
                        ("mirror", ["--flip"]), ("rot0mirror", ["--rotate", "0", "--flip"])]:
        cli.main(["scan", str(tmp_path / name), *extra, "--from-pnm", str(neg_frames[0])])
        out[name] = _jpeg(tmp_path / name / "strip_01.jpg")
    assert not np.array_equal(out["rot0"], out["rot0"][::-1, ::-1])
    # (the mid-tone sampling is not rotation invariant on tiny images: tolerance 16)
    assert np.abs(out["default"] - out["rot0"][::-1, ::-1]).mean() < 16      # 180 deg by default
    assert np.abs(out["default"] - out["rot0"][:, ::-1]).mean() > 40         # not just a mirror
    assert np.abs(out["mirror"] - out["default"][:, ::-1]).mean() < 16       # mirror: left-right only
    assert np.abs(out["rot0mirror"] - out["rot0"][:, ::-1]).mean() < 16


def test_dust_removes_realistic_sized_specks_and_a_hair_in_a_full_frame(tmp_path):
    from filmscan.pnm import write_pnm
    rng = np.random.default_rng(3)
    h, w = 1600, 1100
    y, x = np.mgrid[0:h, 0:w]
    raw = np.clip((0.55 + 0.25 * np.sin(x / 200.) * np.cos(y / 250.)
                   + rng.normal(0, 0.01, (h, w)))[..., None] * np.array([1, 0.75, 0.45]), 0, 1)
    specks = [(300, 300, 9), (900, 600, 14), (1300, 900, 20)]
    yy, xx = np.ogrid[:h, :w]
    for cy, cx, r in specks:
        raw[(yy - cy) ** 2 + (xx - cx) ** 2 < r * r] = 0.02
    raw[500:800, 700:703] = 0.03                                  # hair
    p = tmp_path / "dusty.pnm"
    write_pnm(p, (raw * 65535).astype(np.uint16))
    cli.main(["scan", str(tmp_path / "a"), "--rotate", "0", "--from-pnm", str(p)])
    cli.main(["scan", str(tmp_path / "b"), "--rotate", "0", "--dust", "0.5", "--from-pnm", str(p)])
    a, b = _jpeg(tmp_path / "a" / "strip_01.jpg"), _jpeg(tmp_path / "b" / "strip_01.jpg")
    for cy, cx, r in specks:                       # raw (cy, cx) -> output (cx, h-1-cy)
        oy, ox = cx, h - 1 - cy
        assert a[oy, ox, 0] > 240 and abs(int(b[oy, ox, 0]) - int(a[oy, ox + 3 * r, 0])) < 60, r
    assert a[701, h - 1 - 650, 0] > 240 and b[701, h - 1 - 650, 0] < 200           # the hair
    assert (a != b).any(axis=2).mean() < 0.06                                       # nothing else touched


def test_cancelled_scan_leaves_no_partial_raw_and_numbering_has_no_gap(tmp_path):
    import threading, time
    from filmscan.session import Session
    sc = _script(tmp_path, "scanimage", """\
        a = sys.argv[1:]
        if a == ["-L"]:
            print("device `avision:libusb:001:031' is a MINOLTA FS-V3"); sys.exit(0)
        sys.stdout.buffer.write(b"P6\\n16 16\\n255\\n" + bytes(range(256)) * 3)
        sys.stdout.flush()
        if a[a.index("--frame") + 1] == "2":
            time.sleep(30)                       # hangs after a partial image
        """)
    out = tmp_path / "o"
    stop = threading.Event()
    threading.Timer(2.0, stop.set).start()
    s = Session()
    try:
        s.acquire(["--frames", "3", "--scanimage", str(sc), "--pause", "0", "--keep-raw",
                   "--depth", "8", "--no-autofocus"], cancelled=stop.is_set, outdir=out)
    except ValueError:
        pass
    assert sorted(p.name for p in (out / "raw").glob("*.pnm")) == ["strip_01.pnm"]   # no partial 02
    s2 = Session()
    s2.acquire(["--frames", "1", "--scanimage", str(sc), "--pause", "0", "--keep-raw",
                "--depth", "8", "--no-autofocus"], outdir=out)
    names = sorted(p.name for p in out.glob("*.jpg"))
    assert names == ["strip_01.jpg", "strip_02.jpg"]          # 02 was free again: no gap
    s.close(); s2.close()


def test_new_scan_fills_the_number_of_a_deleted_bad_frame(tmp_path):
    from filmscan.session import Session
    sc = _script(tmp_path, "scanimage", """\
        a = sys.argv[1:]
        if a == ["-L"]:
            print("device `avision:libusb:001:031' is a MINOLTA FS-V3"); sys.exit(0)
        sys.stdout.buffer.write(b"P6\\n16 16\\n255\\n" + bytes(range(256)) * 3)
        """)
    out = tmp_path / "o"
    extra = ["--scanimage", str(sc), "--pause", "0", "--keep-raw", "--depth", "8",
             "--no-autofocus", "--name", "roll"]
    s = Session()
    s.acquire(["--frames", "3", *extra], outdir=out)
    for ext in ("jpg",):                         # the user throws the picture of frame 3 away
        (out / f"roll_03.{ext}").unlink()
    s.acquire(["--frames", "2", *extra], outdir=out)
    assert sorted(p.name for p in out.glob("*.jpg")) == [f"roll_0{i}.jpg" for i in (1, 2, 3, 4)]
    assert sorted(p.name for p in (out / "raw").iterdir()) == [
        "roll_01.pnm", "roll_02.pnm", "roll_03.pnm", "roll_03.unused.pnm", "roll_04.pnm"]
    s.close()


def _fake(tmp_path, record):
    return _script(tmp_path, "scanimage", f"""\
        a = sys.argv[1:]
        if a == ["-L"]:
            print("device `avision:libusb:001:031' is a MINOLTA FS-V3"); sys.exit(0)
        open({str(record)!r}, "a").write(" ".join(a) + "\\n")
        sys.stderr.write("[20:00:00.1] [avision] debug line\\n")
        if "--help" in a:
            sys.exit(0)
        sys.stdout.buffer.write(b"P6\\n16 16\\n255\\n" + bytes(range(256)) * 3)
        """)


def test_every_run_gets_its_own_log_and_old_ones_are_pruned(tmp_path, monkeypatch):
    from filmscan import scan
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(scan, "RUNS_KEEP", 3)
    sc = _fake(tmp_path, tmp_path / "rec")
    cli.main(["scan", str(tmp_path / "o"), "--frames", "5", "--scanimage", str(sc),
              "--pause", "0", "--depth", "8", "--no-autofocus"])
    runs = sorted((tmp_path / "cache" / "filmscan" / "runs").glob("*.log"))
    assert len(runs) == 3 and runs[-1].name.endswith("-frame5.log")
    text = runs[-1].read_text()
    assert "--frame 5" in text and "exit code 0" in text and "debug line" in text
    assert (tmp_path / "cache" / "filmscan" / "last-scan.log").read_text() == text


def test_scan_refuses_to_start_without_a_holder(tmp_path, monkeypatch, capsys):
    rec = tmp_path / "rec"
    sc = _fake(tmp_path, rec)
    monkeypatch.setattr(cli, "holder_state", lambda *a, **k: False)
    rc = cli.main(["scan", str(tmp_path / "o"), "--frames", "2", "--scanimage", str(sc),
                   "--depth", "8", "--no-autofocus", "--device", "dev"])
    assert rc == 1 and not rec.exists()                        # nothing was scanned
    assert "No film holder detected" in capsys.readouterr().err
    monkeypatch.setattr(cli, "holder_state", lambda *a, **k: True)   # holder in: scans
    assert cli.main(["scan", str(tmp_path / "o"), "--frames", "1", "--scanimage", str(sc),
                     "--depth", "8", "--no-autofocus", "--device", "dev"]) == 0


def test_holder_state_reads_the_backend_output(tmp_path, real_holder_state):
    for text, want in [("sane_open: film holder is inserted, calibration skipped", True),
                       ("sane_open: early calibration for film scanner.", False),
                       ("nothing useful", None)]:
        sc = _script(tmp_path, "scanimage", f"""\
            sys.stderr.write({text!r} + "\\n")
            """)
        assert real_holder_state(str(sc), "dev") is want


def test_start_sequence_asks_again_while_no_holder_is_detected(tmp_path, monkeypatch):
    answers = iter([False, False, True])
    monkeypatch.setattr(cli, "holder_state", lambda *a, **k: next(answers))
    monkeypatch.setattr(cli, "backend_calibrate", lambda *a, **k: None)
    asked = []
    args = cli.build_parser().parse_args(["scan", str(tmp_path), "--device", "dev"])
    cli.start_sequence(args, lambda m: None, ask=asked.append)
    assert sum("Insert the film holder" in a for a in asked) == 3       # until it is detected


def test_fixed_focus_turns_the_autofocus_off(tmp_path):
    rec = tmp_path / "rec"
    sc = _fake(tmp_path, rec)
    cli.main(["scan", str(tmp_path / "o"), "--frames", "2", "--scanimage", str(sc),
              "--pause", "0", "--depth", "8", "--focus", "-25", "--device", "dev"])
    lines = rec.read_text().splitlines()
    assert len(lines) == 2 and all("--focus -25" in l and "autofocus" not in l for l in lines)


def test_cancel_stops_scanimage_gently_with_sigint(tmp_path, monkeypatch):
    import threading
    from filmscan import scan
    marker = tmp_path / "got-sigint"
    sc = _script(tmp_path, "scanimage", f"""\
        import signal
        a = sys.argv[1:]
        def bye(*x):
            open({str(marker)!r}, "w").write("x"); sys.exit(0)
        signal.signal(signal.SIGINT, bye)
        sys.stdout.buffer.write(b"P6\\n")
        sys.stdout.flush()
        time.sleep(60)
        """)
    stop = threading.Event()
    threading.Timer(1.0, stop.set).start()
    msgs = []
    with pytest.raises(scan.ScanError, match="cancelled"):
        scan.run_streamed([str(sc), "--frame", "1"], tmp_path / "out.pnm", 60, msgs.append, stop.is_set)
    assert marker.exists()                                   # it could clean up: not killed
    assert any("SIGINT" in m for m in msgs) and not any("killing" in m for m in msgs)


def test_stubborn_scanimage_is_killed_only_at_the_end(tmp_path, monkeypatch):
    import threading
    from filmscan import scan
    monkeypatch.setattr(scan, "GRACE_INT", 0.4)
    monkeypatch.setattr(scan, "GRACE_TERM", 0.4)
    sc = _script(tmp_path, "scanimage", """\
        import signal
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        time.sleep(60)
        """)
    stop = threading.Event()
    threading.Timer(0.5, stop.set).start()
    msgs = []
    with pytest.raises(scan.ScanError):
        scan.run_streamed([str(sc)], None, 60, msgs.append, stop.is_set)
    assert [m for m in msgs if "SIGINT" in m or "SIGTERM" in m or "killing" in m] and \
        any("killing" in m for m in msgs)


def test_single_frame_scan_only_scans_that_frame(fake_scanimage, tmp_path, capsys):
    out = tmp_path / "o"
    base = ["scan", str(out), "--name", "r", "--scanimage", str(fake_scanimage)]
    cli.main(base + ["--frames", "1"])
    cli.main(base + ["--frames", "3-3"])   # a single frame: next free number, nothing replaced
    assert sorted(p.name for p in out.glob("r_*.jpg")) == ["r_01.jpg", "r_02.jpg"]
    old = (out / "r_01.jpg").read_bytes()
    (out / "r_01.jpg").write_bytes(b"old")
    cli.main(base + ["--frames", "1", "--replace"])   # frame 1 replaces picture 1
    assert sorted(p.name for p in out.glob("r_*.jpg")) == ["r_01.jpg", "r_02.jpg"]
    assert (out / "r_01.jpg").read_bytes() != b"old"   # replaced by the new scan
    assert "frame 1 -> 01" in capsys.readouterr().err
