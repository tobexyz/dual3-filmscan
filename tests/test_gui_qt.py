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
    monkeypatch.setattr(device, "read_calibration", lambda log, **kw: (
        log("dark ok"), calls.append(("cal",))))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(tmp_path / "f.bin"), ""))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a: str(tmp_path))
    answer = [QMessageBox.No]
    monkeypatch.setattr(QMessageBox, "question", lambda *a: answer[0])
    w = MainWindow()
    w._firmware_file()
    assert all(not a.isEnabled() for a in w.scanner_actions)   # busy
    pump(qapp, lambda: not w.busy)
    w._firmware_dir()
    pump(qapp, lambda: not w.busy and len(calls) == 2)
    w._calibrate()                      # declined: nothing runs
    assert not w.busy and len(calls) == 2
    answer[0] = QMessageBox.Yes
    w._calibrate()
    pump(qapp, lambda: not w.busy and len(calls) == 3)
    assert not errors and calls[0] == ("fw", tmp_path / "f.bin") and calls[1] == ("fw", tmp_path)
    assert "dark ok" in w.log.toPlainText()
    monkeypatch.setattr(device, "read_calibration", lambda log, **kw: (_ for _ in ()).throw(
        device.DeviceError("no scanner")))
    w._calibrate()
    pump(qapp, lambda: errors)
    assert errors == ["no scanner"]
    w.close()
