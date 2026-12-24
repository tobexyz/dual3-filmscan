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
