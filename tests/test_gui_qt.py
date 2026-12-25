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
    assert calls[2:] == [("cal",), ("insert",)] and w.calibrated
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
    assert w.calib_check.isChecked() and not w.autofocus.isChecked()   # proven sequence by default
    monkeypatch.setattr(w, "_acquire", lambda: order.append("scan"))
    monkeypatch.setattr(w, "_tell_insert_holder", lambda: order.append("insert"))
    answers = iter(["cancel", "go"])
    monkeypatch.setattr(w, "_ask_remove_holder", lambda: next(answers))
    w._scan()                       # cancelled: nothing runs, still uncalibrated
    assert order == [] and not w.calibrated
    w._scan()                       # calibrate, ask for the holder, then scan
    pump(qapp, lambda: order == ["cal", "insert", "scan"])
    w._scan()                       # calibrated once per session
    assert order[-1] == "scan" and order.count("cal") == 1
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
    w.startup_check()
    pump(qapp, lambda: w.calibrated and not w.busy)
    assert w.scanner_label.text() == "avision:libusb:001:031" and order == []
    w2 = MainWindow()
    monkeypatch.setattr(w2, "_acquire", lambda: order.append("scan2"))
    w2.calib_check.setChecked(False)
    w2.startup_check()
    pump(qapp, lambda: not w2.busy and w2.scanner_label.text() != "looking for the scanner …")
    w2._scan()
    assert order == ["scan2"] and not w2.calibrated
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
    assert not w.sixteen.isChecked() and w.sixteen.isEnabled()
    w.sixteen.setChecked(True)
    assert w.tiff16.isChecked()
    w.sixteen.setChecked(False)
    assert w.tiff16.isChecked()           # an explicit TIFF choice stays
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
    monkeypatch.setattr(w, "_tell_insert_holder", lambda: events.append("insert"))
    monkeypatch.setattr(w.session, "acquire", lambda *a, **k: (_ for _ in ()).throw(ValueError("stop")))
    monkeypatch.setattr(QMessageBox, "critical", lambda *a: None)
    w._calibrate()
    pump(qapp, lambda: not w.busy and events[:3] == ["cal", "start", "insert"])
    assert "stop" not in events                       # idles with the keep-alive running
    w._acquire()                                      # the scan starts: stop it first
    assert events.index("stop") > events.index("start")
    pump(qapp, lambda: not w.busy)
    w.close()
