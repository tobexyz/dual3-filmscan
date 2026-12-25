import os

import pytest

tk = pytest.importorskip("tkinter")


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError:
        pytest.skip("no display (run with xvfb-run)")
    yield r
    r.destroy()


def _pump(app, root, until, steps=300):
    import time
    for _ in range(steps):
        root.update()
        if until():
            return
        time.sleep(0.05)
    raise AssertionError("timeout")


def test_gui_loads_pnm_rotates_and_saves(root, neg_frames, tmp_path):
    from tkinter import messagebox
    from filmscan.gui_tk import App
    errors = []
    messagebox.showerror = lambda t, m: errors.append(m)
    app = App(root)
    app.pnm_files = list(map(str, neg_frames))
    app.frames.set("3")
    app._acquire()
    _pump(app, root, lambda: errors or (len(app.photos) == 3 and not app.busy))
    assert not errors, errors
    app._rotate(1, 90)
    _pump(app, root, lambda: app.busy)
    _pump(app, root, lambda: not app.busy)
    assert app.session.rotation == {1: 90}
    app.outdir.set(str(tmp_path / "saved"))
    app._save()
    _pump(app, root, lambda: not app.busy and (tmp_path / "saved" / "strip_03.jpg").exists())


def test_gui_scanner_menu(root, tmp_path, monkeypatch):
    from tkinter import filedialog, messagebox
    from filmscan import device
    from filmscan.gui_tk import App
    calls, errors = [], []
    monkeypatch.setattr(device, "upload_firmware", lambda path, log, **kw: (
        log("uploading"), calls.append(("fw", path))))
    monkeypatch.setattr(device, "read_calibration", lambda log, **kw: (
        log("dark ok"), calls.append(("cal",))))
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **kw: str(tmp_path / "f.bin"))
    monkeypatch.setattr(filedialog, "askdirectory", lambda **kw: str(tmp_path))
    answer = [False]
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **kw: answer[0])
    monkeypatch.setattr(messagebox, "showerror", lambda t, m: errors.append(m))
    app = App(root)
    app._firmware_file()
    _pump(app, root, lambda: not app.busy and len(calls) == 1)
    app._firmware_dir()
    _pump(app, root, lambda: not app.busy and len(calls) == 2)
    app._calibrate()                    # declined
    assert not app.busy and len(calls) == 2
    answer[0] = True
    app._calibrate()
    _pump(app, root, lambda: not app.busy and len(calls) == 3)
    assert not errors and calls[1] == ("fw", tmp_path)
