import os
import time

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def pump(qapp, cond, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        qapp.processEvents()
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("timeout")


def test_qt_load_rotate_save(qapp, neg_frames, tmp_path, monkeypatch):
    from filmscan.gui_qt import MainWindow
    errors = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a: errors.append(a[-1]))
    w = MainWindow()
    w.show()
    w.pnm_files = list(map(str, neg_frames))
    w.frames.setText("3")
    w.prefix.setText("roll")
    w._acquire()
    pump(qapp, lambda: errors or (w.thumbs.count() == 3 and not w.busy))
    assert not errors, errors
    assert w.thumbs.currentRow() == 0 and not w.preview.pixmap().isNull()
    w.thumbs.setCurrentRow(1)
    w._rotate_selected(90)
    pump(qapp, lambda: w.busy)
    pump(qapp, lambda: not w.busy)
    assert w.session.rotation == {2: 90} and w.thumbs.currentRow() == 1
    w.outdir.setText(str(tmp_path / "o"))
    w._save()
    pump(qapp, lambda: not w.busy and (tmp_path / "o" / "roll_03.jpg").exists())
    # saving again continues numbering instead of overwriting
    w._save()
    pump(qapp, lambda: not w.busy and (tmp_path / "o" / "roll_06.jpg").exists())
    w.close()


def test_qt_error_is_shown(qapp, tmp_path, monkeypatch):
    from filmscan.gui_qt import MainWindow
    errors = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a: errors.append(a[-1]))
    w = MainWindow()
    w.pnm_files = [str(tmp_path / "missing.pnm")]
    w._acquire()
    pump(qapp, lambda: errors)
    assert "not found" in errors[0] and not w.busy
    w.close()


def test_launcher_prefers_qt_and_falls_back(monkeypatch):
    import sys
    from filmscan import gui
    called = []
    monkeypatch.setitem(sys.modules, "filmscan.gui_qt",
                        type(sys)("q")); sys.modules["filmscan.gui_qt"].main = lambda a: called.append("qt") or 0
    monkeypatch.setitem(sys.modules, "filmscan.gui_tk",
                        type(sys)("t")); sys.modules["filmscan.gui_tk"].main = lambda a: called.append("tk") or 0
    assert gui.main([]) == 0 and called == ["qt"]
    assert gui.main(["--tk"]) == 0 and called == ["qt", "tk"]
    monkeypatch.delitem(sys.modules, "filmscan.gui_qt")
    monkeypatch.setitem(sys.modules, "PySide6", None)   # import fails
    import builtins
    real = builtins.__import__
    monkeypatch.setattr(builtins, "__import__",
                        lambda n, *a, **k: (_ for _ in ()).throw(ImportError("no pyside"))
                        if n.endswith("gui_qt") or n == "PySide6" else real(n, *a, **k))
    assert gui.main([]) == 0 and called[-1] == "tk"
    assert gui.main(["--qt"]) == 2


def test_qt_scanner_menu(qapp, tmp_path, monkeypatch):
    from filmscan import device
    from filmscan.gui_qt import MainWindow
    from PySide6.QtWidgets import QFileDialog
    errors, calls = [], []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a: errors.append(a[-1]))
    monkeypatch.setattr(device, "upload_firmware", lambda path, log, **kw: (
        log("uploading"), calls.append(("fw", path))))
    import filmscan.gui_qt as g
    monkeypatch.setattr(g, "run_backend_calibration", lambda log, cancelled=None: (
        log("dark ok"), calls.append(("cal",))))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(tmp_path / "f.bin"), ""))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a: str(tmp_path))
    answer = ["cancel"]
    w = MainWindow()
    monkeypatch.setattr(w, "_ask_remove_holder", lambda: answer[0])
    monkeypatch.setattr(w, "_tell_insert_holder", lambda: calls.append(("insert",)))
    monkeypatch.setattr(w, "_tell_ready", lambda: calls.append(("ready",)))
    w._firmware_file()
    assert all(not a.isEnabled() for a in w.scanner_actions)   # busy
    pump(qapp, lambda: not w.busy)
    w._firmware_dir()
    pump(qapp, lambda: not w.busy and len(calls) == 2)
    w._calibrate()                      # declined: nothing runs
    assert not w.busy and len(calls) == 2
    answer[0] = "go"
    w._calibrate()
    pump(qapp, lambda: not w.busy and len(calls) == 4)
    assert calls[2:] == [("cal",), ("ready",)] and w.calibrated      # nothing else happens
    assert not errors and calls[0] == ("fw", tmp_path / "f.bin") and calls[1] == ("fw", tmp_path)
    assert "dark ok" in w.log.toPlainText()
    monkeypatch.setattr(device, "read_calibration", lambda log, **kw: (_ for _ in ()).throw(
        device.DeviceError("no scanner")))
    w._calibrate_raw()
    pump(qapp, lambda: errors)
    assert errors == ["no scanner"]
    w.close()


def test_qt_calibration_before_first_scan(qapp, monkeypatch):
    from filmscan import device
    from filmscan.gui_qt import MainWindow
    order = []
    import filmscan.gui_qt as g
    monkeypatch.setattr(g, "run_backend_calibration", lambda log, cancelled=None: order.append("cal"))
    w = MainWindow()
    assert w.calib_check.isChecked() and w.autofocus.isChecked() and not w.autofocus_each.isChecked()
    assert w.sixteen.isChecked() and not w.flip_check.isChecked()
    monkeypatch.setattr(w, "_acquire", lambda: order.append("scan"))
    monkeypatch.setattr(w, "_tell_insert_holder", lambda: order.append("insert"))
    offers = iter(["cancel", "calibrate"])
    offered = []
    monkeypatch.setattr(w, "_offer_calibration", lambda: (offered.append(1), next(offers))[1])
    monkeypatch.setattr(w, "_ask_remove_holder", lambda: "go")
    w._scan()                       # offered, cancelled: nothing runs, still uncalibrated
    assert order == [] and not w.calibrated and len(offered) == 1
    w._scan()                       # calibrate, ask for the holder, then scan
    pump(qapp, lambda: order == ["cal", "insert", "scan"])
    w._scan()                       # calibrated once per session
    assert order[-1] == "scan" and order.count("cal") == 1 and len(offered) == 2
    w.close()


def test_qt_scan_without_calibrating_and_startup_does_not_calibrate(qapp, monkeypatch):
    import filmscan.gui_qt as g
    from filmscan.gui_qt import MainWindow
    calls = []
    monkeypatch.setattr(g, "find_scanner", lambda: "avision:libusb:001:031")
    monkeypatch.setattr(g, "run_backend_calibration", lambda log, cancelled=None: calls.append("cal"))
    monkeypatch.setattr(g, "check_holder", lambda log, cancelled=None: calls.append("check") or True)
    w = MainWindow()
    monkeypatch.setattr(w, "_acquire", lambda: calls.append("scan"))
    monkeypatch.setattr(w, "_offer_calibration", lambda: "scan")
    w.startup_check()
    pump(qapp, lambda: w.scanner_label.text() == "avision:libusb:001:031" and not w.busy)
    assert calls == [] and "not calibrated yet" in w.log.toPlainText()
    w._scan()                       # chosen: scan without calibrating (holder is still checked)
    pump(qapp, lambda: calls == ["check", "scan"])
    w.close()


def test_qt_skip_and_disabled_calibration(qapp, monkeypatch):
    from filmscan.gui_qt import MainWindow
    order = []
    import filmscan.gui_qt as g
    monkeypatch.setattr(g, "find_scanner", lambda: "avision:libusb:001:031")
    w = MainWindow()
    w.calib_check.setChecked(True)
    monkeypatch.setattr(w, "_acquire", lambda: order.append("scan"))
    monkeypatch.setattr(w, "_ask_remove_holder", lambda: "skip")
    monkeypatch.setattr(w, "_tell_ready", lambda: None)
    w.startup_check()
    pump(qapp, lambda: w.scanner_label.text() == "avision:libusb:001:031" and not w.busy)
    w._calibrate()
    pump(qapp, lambda: w.calibrated and not w.busy)
    assert order == []
    w2 = MainWindow()
    monkeypatch.setattr(w2, "_acquire", lambda: order.append("scan2"))
    w2.calib_check.setChecked(False)
    monkeypatch.setattr(g, "check_holder", lambda log, cancelled=None: True)
    w2.startup_check()
    pump(qapp, lambda: not w2.busy and w2.scanner_label.text() != "looking for the scanner …")
    w2._scan()
    pump(qapp, lambda: order == ["scan2"])
    assert not w2.calibrated
    w.close(); w2.close()


def test_qt_guide(qapp, monkeypatch):
    from filmscan.gui_qt import MainWindow
    from PySide6.QtWidgets import QDialog
    shown = []
    monkeypatch.setattr(QDialog, "exec", lambda self: shown.append(self.findChild(
        __import__("PySide6.QtWidgets", fromlist=["QPlainTextEdit"]).QPlainTextEdit).toPlainText()))
    w = MainWindow()
    w._show_guide()
    assert "Take the film holder OUT" in shown[0] and "Save JPEGs" in shown[0]
    w.close()


def test_qt_16bit_checkbox_ticks_tiff(qapp):
    from filmscan.gui_qt import MainWindow
    w = MainWindow()
    assert w.sixteen.isChecked() and w.sixteen.isEnabled() and w.tiff16.isChecked()
    w.tiff16.setChecked(False)
    w.sixteen.setChecked(False)
    assert not w.tiff16.isChecked()
    w.sixteen.setChecked(True)
    assert w.tiff16.isChecked()           # 16 bit ticks the TIFF
    w.close()


def test_qt_keepalive_runs_after_calibration_until_the_scan(qapp, monkeypatch):
    import filmscan.gui_qt as g
    from filmscan.gui_qt import MainWindow
    events = []

    class FakeKA:
        def start(self): events.append("start"); return self
        def stop(self): events.append("stop")

    monkeypatch.setattr(g, "make_keepalive", lambda log: FakeKA())
    monkeypatch.setattr(g, "run_backend_calibration", lambda log, cancelled=None: events.append("cal"))
    w = MainWindow()
    monkeypatch.setattr(w, "_ask_remove_holder", lambda: "go")
    monkeypatch.setattr(w, "_tell_ready", lambda: events.append("ready"))
    monkeypatch.setattr(w.session, "acquire", lambda *a, **k: (_ for _ in ()).throw(ValueError("stop")))
    monkeypatch.setattr(QMessageBox, "critical", lambda *a: None)
    monkeypatch.setattr(g, "check_holder", lambda log, cancelled=None: events.append("check") or True)
    monkeypatch.setattr(g, "SETTLE_SECONDS", 0.5)
    monkeypatch.setattr(g._cli, "sleep_cancellable", lambda *a, **k: None)
    w._calibrate()
    pump(qapp, lambda: not w.busy)
    assert events == ["cal", "ready"]                 # after the calibration nothing else happens
    w._scan()                                         # only Scan checks the holder, waits, scans
    pump(qapp, lambda: not w.busy and "stop" in events)
    assert events[2:5] == ["check", "start", "stop"]
    w.close()


def test_qt_gui_flow_never_overlaps_scanimage_runs(qapp, tmp_path, monkeypatch):
    """calibration -> holder in -> settle (keep-alive pings) -> scan: the activity log must
    show strictly sequential scanimage runs, and no ping after the scan started."""
    import re, stat, sys, textwrap, time
    import filmscan.gui_qt as g
    from filmscan import cli, scan
    from filmscan.gui_qt import MainWindow
    from filmscan.pnm import write_pnm
    from conftest import make_scene, scene_to_negative
    import numpy as np
    neg = tmp_path / "frame.pnm"
    write_pnm(neg, (scene_to_negative(make_scene()) * 255).astype(np.uint8))
    sc = tmp_path / "scanimage"
    sc.write_text(f"#!{sys.executable}\nimport sys, time\n" + textwrap.dedent(f"""\
        a = sys.argv[1:]
        if a == ["-L"]:
            sys.stdout.write("device `avision:libusb:001:031' is a MINOLTA FS-V3\\n"); sys.exit(0)
        time.sleep(0.2)
        if a[-1] == "--help":
            sys.stderr.write("[20:00:00.1] [avision] sane_open: early calibration for film scanner.\\n"); sys.exit(0)
        sys.stdout.buffer.write(open({str(neg)!r}, "rb").read())
        """))
    sc.chmod(sc.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("FILMSCAN_SCANIMAGE", str(sc))
    monkeypatch.delenv("FILMSCAN_DEVICE", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(scan, "KEEPALIVE_INTERVAL", 0.1)
    monkeypatch.setattr(g, "SETTLE_SECONDS", 0.8)
    monkeypatch.setattr(cli, "sleep_cancellable", lambda s, c=lambda: False: time.sleep(s))
    monkeypatch.setattr(QMessageBox, "critical", lambda *a: None)
    w = MainWindow()
    w.outdir.setText(str(tmp_path / "out"))
    w.frames.setText("1")
    monkeypatch.setattr(w, "_ask_remove_holder", lambda: "go")
    monkeypatch.setattr(w, "_offer_calibration", lambda: "calibrate")
    monkeypatch.setattr(w, "_tell_insert_holder", lambda: None)
    w._refresh_device()
    pump(qapp, lambda: not w.busy)
    w._scan()
    pump(qapp, lambda: not w.busy and w.thumbs.count() == 1, timeout=60)
    log = (tmp_path / "cache" / "filmscan" / "activity.log").read_text().splitlines()
    open_runs, last_ping_end, scan_start = 0, -1, None
    for i, line in enumerate(log):
        if re.search(r"start", line):
            open_runs += 1
            if "--frame 1" in line:
                scan_start = i
        elif re.search(r" end", line):
            open_runs -= 1
            if "keep-alive" in line:
                last_ping_end = i
        assert 0 <= open_runs <= 1, (i, line)
    assert open_runs == 0 and scan_start is not None and last_ping_end < scan_start
    assert any("keep-alive ping" in l for l in log)
    w.close()


def test_refresh_button_click_does_not_pass_its_bool_as_callback(qapp, monkeypatch):
    from filmscan.gui_qt import MainWindow
    import filmscan.gui_qt as g
    monkeypatch.setattr(g, "find_scanner", lambda: "avision:libusb:001:001")
    w = MainWindow()
    w.btn_refresh.click()
    pump(qapp, lambda: not w.busy)
    assert "avision:libusb:001:001" in w.scanner_label.text()
    w.close()


def test_qt_adjust_sliders_change_preview_and_saved_file(qapp, neg_frames, tmp_path, monkeypatch):
    import numpy as np
    from PIL import Image
    from filmscan.gui_qt import MainWindow
    errors = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a: errors.append(a[-1]))
    w = MainWindow()
    w.pnm_files = list(map(str, neg_frames))
    w.frames.setText("3")
    w.prefix.setText("roll")
    w.outdir.setText(str(tmp_path / "o"))
    w._acquire()
    pump(qapp, lambda: errors or (w.thumbs.count() == 3 and not w.busy))
    assert not errors, errors
    w.thumbs.setCurrentRow(1)
    assert w.adj_sliders["exposure"].isEnabled()
    before = w.session.adjusted_preview(2).mean()
    w.adj_sliders["exposure"].setValue(-100)          # -1 EV on frame 2
    pump(qapp, lambda: not w._adj_timer.isActive())
    assert w.session.get_adjust(2).exposure == -1.0 and w.session.get_adjust(1).exposure == 0
    assert w.session.adjusted_preview(2).mean() < before - 5
    w.thumbs.setCurrentRow(0)                          # sliders follow the selection
    assert w.adj_sliders["exposure"].value() == 0
    w._save()
    pump(qapp, lambda: not w.busy and (tmp_path / "o" / "roll_02.jpg").exists())
    dark = np.asarray(Image.open(tmp_path / "o" / "roll_02.jpg")).mean()
    plain = np.asarray(Image.open(tmp_path / "o" / "roll_01.jpg")).mean()
    assert dark < plain      # frame 2 saved with its correction (frame 1 untouched)
    w.close()


def test_qt_crop_sliders_shrink_the_saved_picture(qapp, neg_frames, tmp_path, monkeypatch):
    from PIL import Image
    from filmscan.gui_qt import MainWindow
    w = MainWindow()
    w.pnm_files = list(map(str, neg_frames))
    w.frames.setText("3")
    w.prefix.setText("roll")
    w.outdir.setText(str(tmp_path / "o"))
    w._acquire()
    pump(qapp, lambda: w.thumbs.count() == 3 and not w.busy)
    w.thumbs.setCurrentRow(1)
    w.adj_sliders["crop_l"].setValue(25)
    w.adj_sliders["crop_t"].setValue(10)
    pump(qapp, lambda: not w._adj_timer.isActive())
    a = w.session.get_adjust(2)
    assert a.crop_l == 0.25 and a.crop_t == 0.10 and a.crop_r == 0
    w._save()
    pump(qapp, lambda: not w.busy and (tmp_path / "o" / "roll_02.jpg").exists())
    s1 = Image.open(tmp_path / "o" / "roll_01.jpg").size
    s2 = Image.open(tmp_path / "o" / "roll_02.jpg").size
    assert s2[0] < s1[0] * 0.8 and s2[1] < s1[1] * 0.95
    w.close()


def test_qt_orientation_checkboxes_really_change_the_saved_pictures(qapp, neg_frames, tmp_path):
    import numpy as np
    from PIL import Image
    from filmscan.gui_qt import MainWindow
    w = MainWindow()
    assert w.rotate_check.isChecked() and not w.flip_check.isChecked()
    shots = {}
    for name, rot, flip in [("std", True, False), ("noRot", False, False), ("mirror", True, True)]:
        w.rotate_check.setChecked(rot)
        w.flip_check.setChecked(flip)
        w.pnm_files = [str(neg_frames[0])]
        w.frames.setText("1")
        w.prefix.setText(name)
        w.outdir.setText(str(tmp_path / name))
        w._acquire()
        pump(qapp, lambda: w.thumbs.count() == 1 and not w.busy)
        w._save()
        pump(qapp, lambda: not w.busy and (tmp_path / name / f"{name}_01.jpg").exists())
        shots[name] = np.asarray(Image.open(tmp_path / name / f"{name}_01.jpg")).astype(int)
    assert np.abs(shots["std"] - shots["noRot"][::-1, ::-1]).mean() < 16
    assert np.abs(shots["std"] - shots["noRot"][:, ::-1]).mean() > 40
    assert np.abs(shots["mirror"] - shots["std"][:, ::-1]).mean() < 16
    assert not np.array_equal(shots["mirror"], shots["std"])
    w.close()


def test_qt_click_on_preview_opens_full_view_and_dust_setting_is_passed(qapp, neg_frames, tmp_path, monkeypatch):
    import filmscan.gui_qt as g
    w = g.MainWindow()
    w.dust_spin.setValue(0.4)
    assert "--dust" in w._extra_args() and "0.4" in w._extra_args()
    w.pnm_files = list(map(str, neg_frames))
    w.frames.setText("3")
    w._acquire()
    pump(qapp, lambda: w.thumbs.count() == 3 and not w.busy)
    shown = []

    class FakeViewer:
        def __init__(self, parent, pix, title):
            shown.append((pix.width(), pix.height(), title))

        def exec(self):
            pass

    Real = g.ImageViewer
    monkeypatch.setattr(g, "ImageViewer", FakeViewer)
    w.preview.clicked.emit()
    assert shown and shown[0][:2] == (64, 96) and "Frame 1" in shown[0][2]   # render of the frame
    assert w.adj_sliders["dust"].value() == 40 and w.session.get_adjust(1).dust is None
    # the real viewer opens, toggles to 100 % and closes
    v = Real(w, w.pixmaps[1], "t")
    v._zoom = 1.0
    v._apply()
    v.close()
    w.close()


def test_qt_no_holder_blocks_keepalive_and_scan_until_it_is_detected(qapp, monkeypatch):
    import filmscan.gui_qt as g
    from filmscan.gui_qt import MainWindow
    events = []

    class FakeKA:
        def start(self): events.append("start"); return self
        def stop(self): pass

    states = iter([False, True])
    monkeypatch.setattr(g, "make_keepalive", lambda log: FakeKA())
    monkeypatch.setattr(g, "run_backend_calibration", lambda log, cancelled=None: events.append("cal"))
    monkeypatch.setattr(g, "check_holder", lambda log, cancelled=None: (events.append("check"), next(states))[1])
    monkeypatch.setattr(g, "SETTLE_SECONDS", 60)
    w = MainWindow()
    monkeypatch.setattr(w, "_ask_remove_holder", lambda: "go")
    monkeypatch.setattr(w, "_offer_calibration", lambda: "calibrate")
    monkeypatch.setattr(w, "_tell_insert_holder", lambda: events.append("insert"))
    monkeypatch.setattr(w, "_ask_no_holder", lambda: (events.append("no-holder"), True)[1])
    monkeypatch.setattr(w, "_acquire", lambda: events.append("scan"))
    monkeypatch.setattr(g._cli, "sleep_cancellable", lambda *a, **k: None)
    w._scan()
    pump(qapp, lambda: not w.busy and "scan" in events)
    # the first check found no holder: warned and asked again, no keep-alive before the holder
    # was seen; the rest of the settle time is waited with the keep-alive, then the scan
    assert events == ["cal", "insert", "check", "no-holder", "check", "start", "scan"]
    w.close()


def test_qt_no_holder_and_cancel_never_starts_the_keepalive(qapp, monkeypatch):
    import filmscan.gui_qt as g
    from filmscan.gui_qt import MainWindow
    events = []
    monkeypatch.setattr(g, "make_keepalive", lambda log: events.append("ka"))
    monkeypatch.setattr(g, "run_backend_calibration", lambda log, cancelled=None: None)
    monkeypatch.setattr(g, "check_holder", lambda log, cancelled=None: False)
    w = MainWindow()
    monkeypatch.setattr(w, "_ask_remove_holder", lambda: "go")
    monkeypatch.setattr(w, "_offer_calibration", lambda: "calibrate")
    monkeypatch.setattr(w, "_tell_insert_holder", lambda: None)
    monkeypatch.setattr(w, "_ask_no_holder", lambda: False)
    ran = []
    monkeypatch.setattr(w, "_acquire", lambda: ran.append(1))
    w.calib_check.setChecked(True)
    w._scan()
    pump(qapp, lambda: not w.busy)
    assert events == [] and ran == []                  # neither pings nor a scan
    w.close()


def test_qt_menu_calibration_says_to_press_scan_next(qapp, monkeypatch):
    import filmscan.gui_qt as g
    from filmscan.gui_qt import MainWindow
    monkeypatch.setattr(g, "make_keepalive", lambda log: type("K", (), {"start": lambda s: s, "stop": lambda s: None})())
    monkeypatch.setattr(g, "run_backend_calibration", lambda log, cancelled=None: None)
    monkeypatch.setattr(g, "check_holder", lambda log, cancelled=None: True)
    w = MainWindow()
    monkeypatch.setattr(w, "_ask_remove_holder", lambda: "go")
    insert, ready, started = [], [], []
    monkeypatch.setattr(w, "_tell_insert_holder", lambda: insert.append(1))
    monkeypatch.setattr(w, "_tell_ready", lambda: ready.append(1))
    monkeypatch.setattr(w, "_acquire", lambda: started.append(1))
    w._calibrate()
    pump(qapp, lambda: ready)
    assert "Calibrated" in w.cal_status.text()
    assert not started and not insert and not w.busy      # no holder dialog, no check, no scan
    assert getattr(w, "keepalive", None) is None
    w.close()


def test_qt_scan_one_frame_passes_only_that_frame(qapp, monkeypatch):
    from filmscan.gui_qt import MainWindow
    w = MainWindow()
    w.calib_check.setChecked(False)
    import filmscan.gui_qt as g
    monkeypatch.setattr(g, "check_holder", lambda log, cancelled=None: True)
    seen = []
    monkeypatch.setattr(w, "_acquire", lambda: (seen.append(w._extra_args()), setattr(w, "_single", None)))
    w.single_spin.setValue(3)
    assert w.btn_scan.text() == "Scan strip" and not w.single_spin.isEnabled()
    w.mode_single.setChecked(True)
    assert w.btn_scan.text() == "Scan frame 3" and w.single_spin.isEnabled() and not w.frames.isEnabled()
    w._scan()
    pump(qapp, lambda: len(seen) == 1)
    a = seen[0]
    assert a[a.index("--frames") + 1] == "3-3" and "--replace" not in a
    w.replace_check.setChecked(True)
    w._scan()
    pump(qapp, lambda: len(seen) == 2)
    assert "--replace" in seen[1]
    w.mode_strip.setChecked(True)       # back to the whole strip
    assert w.btn_scan.text() == "Scan strip"
    w._scan()
    pump(qapp, lambda: len(seen) == 3)
    a = seen[2]
    assert a[a.index("--frames") + 1] == "6" and "--replace" not in a
    w.close()


def test_qt_settings_are_grouped_and_advanced_is_folded(qapp):
    from PySide6.QtWidgets import QGroupBox
    from filmscan.gui_qt import MainWindow
    w = MainWindow()
    w.show()
    titles = [g.title() for g in w.findChildren(QGroupBox) if g.title()]
    for t in ("Scanner", "Film", "Output", "Scan quality", "Development"):
        assert t in titles
    assert not hasattr(w, "btn_single")
    assert not w.adv_box.isVisible() and not w.focus.isVisible()
    w.adv_toggle.setChecked(True)
    assert w.adv_box.isVisible() and w.focus.isVisible() and w.replace_check.isVisible()
    w.close()


@pytest.fixture(autouse=True)
def _private_settings(tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings
    QSettings.setPath(QSettings.NativeFormat, QSettings.UserScope, str(tmp_path / "qs"))
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path / "qs"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "qs"))


def test_qt_window_never_larger_than_the_screen(qapp):
    from PySide6.QtCore import QSettings
    from filmscan.gui_qt import MainWindow, fit_size, MIN_WINDOW
    assert fit_size((1100, 760), 1920, 1080) == (1100, 760)
    assert fit_size((5000, 5000), 1366, 768) == (1326, 728)          # capped to the screen
    assert fit_size((100, 100), 1920, 1080) == MIN_WINDOW             # not tiny either
    assert fit_size((1100, 760), 800, 500)[1] <= 500 - 40             # small screen wins over the minimum
    st = QSettings("filmscan", "filmscan-gui")
    st.setValue("width", 9000)
    st.setValue("height", 9000)
    w = MainWindow()
    avail = w.screen().availableGeometry()
    assert w.width() <= avail.width() and w.height() <= avail.height()
    assert w.minimumWidth() <= MIN_WINDOW[0] and w.minimumHeight() <= MIN_WINDOW[1]
    assert w.minimumSizeHint().height() <= avail.height()             # content scrolls, it does not push
    w.resize(1000, 700)
    w.close()
    assert int(QSettings("filmscan", "filmscan-gui").value("width")) == 1000


def test_qt_viewer_without_raw_shows_a_message_not_a_traceback(qapp, monkeypatch):
    from filmscan.gui_qt import MainWindow
    from filmscan.session import RawMissing
    from PySide6.QtWidgets import QMessageBox
    w = MainWindow()
    shown = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: shown.append(a[-1]))
    monkeypatch.setattr(w, "_current_frame", lambda: 7)
    monkeypatch.setattr(w.session, "render_full", lambda n: (_ for _ in ()).throw(RawMissing("raw 7 is gone")))
    w._open_viewer()
    assert shown == ["raw 7 is gone"] and "raw 7 is gone" in w.log.toPlainText()
    monkeypatch.setattr(w.session, "adjusted_preview", lambda n: (_ for _ in ()).throw(RawMissing("raw 7 is gone")))
    w._adjust_live()                    # must not raise
    w.close()


def test_qt_ctrl_c_closes_the_window_and_stops_the_worker(qapp):
    import os, signal, threading
    from filmscan.gui_qt import MainWindow, install_sigint
    w = MainWindow()
    w.show()
    stopped = []
    gate = threading.Event()

    def work():                       # stands in for a running scanimage: ends on cancel
        w.cancel.wait(10)
        stopped.append(1)

    w.worker.start(work)
    old = signal.getsignal(signal.SIGINT)
    tick = install_sigint(qapp)
    try:
        os.kill(os.getpid(), signal.SIGINT)
        pump(qapp, lambda: not w.isVisible(), timeout=10)
    finally:
        tick.stop()
        signal.signal(signal.SIGINT, old)
    assert stopped == [1] and not w.isVisible()      # cancelled gently, not abandoned


def test_qt_ctrl_q_is_the_quit_shortcut(qapp):
    from PySide6.QtGui import QKeySequence
    from filmscan.gui_qt import MainWindow
    w = MainWindow()
    assert w.quit_action.shortcut() == QKeySequence(QKeySequence.Quit)
    w.close()
