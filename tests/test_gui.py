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
    import gc
    gc.collect()   # free Tk variables here: a collection in a worker thread stalls for 30 s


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
    import filmscan.gui_tk as g
    monkeypatch.setattr(g, "run_backend_calibration", lambda log, cancelled=None: (
        log("dark ok"), calls.append(("cal",))))
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **kw: str(tmp_path / "f.bin"))
    monkeypatch.setattr(filedialog, "askdirectory", lambda **kw: str(tmp_path))
    answer = [None]   # askyesnocancel: None = cancel
    monkeypatch.setattr(messagebox, "askyesnocancel", lambda *a, **kw: answer[0])
    monkeypatch.setattr(messagebox, "showinfo", lambda *a, **kw: calls.append(("insert",)))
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
    _pump(app, root, lambda: not app.busy and len(calls) == 4)
    assert calls[2:] == [("cal",), ("insert",)] and app.calibrated   # "insert" = the ready dialog
    assert not errors and calls[1] == ("fw", tmp_path)


def test_gui_calibration_before_first_scan(root, monkeypatch):
    from tkinter import messagebox
    import filmscan.gui_tk as g
    from filmscan.gui_tk import App
    order = []
    monkeypatch.setattr(g, "run_backend_calibration", lambda log, cancelled=None: order.append("cal"))
    monkeypatch.setattr(messagebox, "showinfo", lambda *a, **kw: order.append("insert"))
    answers = iter([None, True])
    monkeypatch.setattr(messagebox, "askyesnocancel", lambda *a, **kw: next(answers))
    app = App(root)
    app.calib.set(True)
    monkeypatch.setattr(g, "check_holder", lambda log, cancelled=None: order.append("check") or True)
    monkeypatch.setattr(app, "_acquire", lambda: order.append("scan"))
    offers = iter(["cancel", "calibrate"])
    monkeypatch.setattr(app, "_offer_calibration", lambda: next(offers))
    monkeypatch.setattr(app, "_ask_remove_holder", lambda: "go")
    app._scan()
    assert order == [] and not app.calibrated
    app._scan()
    _pump(app, root, lambda: order == ["cal", "insert", "check", "scan"])
    app._scan()
    _pump(app, root, lambda: order[-2:] == ["check", "scan"] and order.count("cal") == 1 and not app.busy)


def test_gui_startup_detects_scanner_then_calibrates(root, monkeypatch):
    from tkinter import messagebox
    import filmscan.gui_tk as g
    order = []
    monkeypatch.setattr(g, "find_scanner", lambda: order.append("find") or "avision:libusb:001:031")
    monkeypatch.setattr(g, "run_backend_calibration", lambda log, cancelled=None: order.append("cal"))
    monkeypatch.setattr(messagebox, "askyesnocancel", lambda *a, **kw: True)
    monkeypatch.setattr(messagebox, "showinfo", lambda *a, **kw: order.append("insert"))
    app = g.App(root)
    app.calib.set(True)
    app.startup_check()
    _pump(app, root, lambda: order == ["find"] and not app.busy)
    assert app.scanner.get() == "avision:libusb:001:031" and not app.calibrated
    app._calibrate()
    _pump(app, root, lambda: order == ["find", "cal", "insert"] and not app.busy)


def test_gui_keepalive_runs_after_calibration_until_the_scan(root, monkeypatch):
    from tkinter import messagebox
    import filmscan.gui_tk as g
    events = []

    class FakeKA:
        def start(self): events.append("start"); return self
        def stop(self): events.append("stop")

    monkeypatch.setattr(g, "make_keepalive", lambda log: FakeKA())
    monkeypatch.setattr(g, "run_backend_calibration", lambda log, cancelled=None: events.append("cal"))
    monkeypatch.setattr(messagebox, "askyesnocancel", lambda *a, **kw: True)
    monkeypatch.setattr(messagebox, "showinfo", lambda *a, **kw: events.append("insert"))
    monkeypatch.setattr(messagebox, "showerror", lambda *a, **kw: None)
    app = g.App(root)
    monkeypatch.setattr(app.session, "acquire", lambda *a, **k: (_ for _ in ()).throw(ValueError("x")))
    monkeypatch.setattr(g, "check_holder", lambda log, cancelled=None: events.append("check") or True)
    monkeypatch.setattr(g, "SETTLE_SECONDS", 0.5)
    monkeypatch.setattr(g._cli, "sleep_cancellable", lambda *a, **k: None)
    app._calibrate()
    _pump(app, root, lambda: not app.busy and events == ["cal", "insert"])   # insert = ready dialog
    app.calib.set(False)
    app._scan()                    # only Scan checks the holder, waits (keep-alive), then scans
    _pump(app, root, lambda: not app.busy and "stop" in events)
    assert events[2:5] == ["check", "start", "stop"]


def test_gui_adjust_sliders_and_crop(root, neg_frames, tmp_path, monkeypatch):
    from tkinter import messagebox
    from PIL import Image
    from filmscan.gui_tk import App
    errors = []
    monkeypatch.setattr(messagebox, "showerror", lambda t, m: errors.append(m))
    app = App(root)
    app.pnm_files = list(map(str, neg_frames))
    app.frames.set("3")
    app._acquire()
    _pump(app, root, lambda: errors or (len(app.photos) == 3 and not app.busy))
    assert not errors, errors
    assert "disabled" in app.adj_scales[0].state()      # nothing selected yet
    app._select_frame(2)
    assert "disabled" not in str(app.adj_scales[0].state())
    app.adj_vars["exposure"].set(-1.0)
    app.adj_vars["crop_l"].set(0.25)
    app._adjust_changed()
    _pump(app, root, lambda: app._adj_job is None)
    a = app.session.get_adjust(2)
    assert a.exposure == -1.0 and a.crop_l == 0.25 and a.headroom is None and a.dust is None
    assert app.session.get_adjust(1).neutral()
    app._select_frame(1)
    assert app.adj_vars["exposure"].get() == 0
    app.outdir.set(str(tmp_path / "saved"))
    app._save()
    _pump(app, root, lambda: not app.busy and (tmp_path / "saved" / "strip_03.jpg").exists())
    w2 = Image.open(tmp_path / "saved" / "strip_02.jpg").size[0]
    w1 = Image.open(tmp_path / "saved" / "strip_01.jpg").size[0]
    assert w2 < w1 * 0.8     # frame 2 cropped 25 % from the left


def test_gui_viewer_and_global_dust(root, neg_frames, tmp_path, monkeypatch):
    from tkinter import messagebox
    from filmscan import gui_tk
    from filmscan.gui_tk import App
    errors = []
    monkeypatch.setattr(messagebox, "showerror", lambda t, m: errors.append(m))
    app = App(root)
    app.pnm_files = list(map(str, neg_frames))
    app.frames.set("3")
    app.dust_global.set(0.4)
    assert "--dust" in app._extra_args() and "0.4" in app._extra_args()
    app._acquire()
    _pump(app, root, lambda: errors or (len(app.photos) == 3 and not app.busy))
    assert not errors, errors
    app._select_frame(1)
    assert abs(app.adj_vars["dust"].get() - 0.4) < 1e-6        # the slider follows the setting
    assert app.session.get_adjust(1).dust is None
    app._open_viewer()
    viewers = [w for w in root.winfo_children() if isinstance(w, gui_tk.ViewerWindow)]
    assert len(viewers) == 1
    root.update()
    viewers[0]._release(None)                                    # click: 100 %
    assert viewers[0].zoom100
    viewers[0].destroy()


def test_gui_no_holder_means_no_keepalive_and_no_scan(root, monkeypatch):
    from filmscan import gui_tk
    from filmscan.gui_tk import App
    events = []
    monkeypatch.setattr(gui_tk, "make_keepalive", lambda log: events.append("ka"))
    monkeypatch.setattr(gui_tk, "run_backend_calibration", lambda log, cancelled=None: None)
    monkeypatch.setattr(gui_tk, "check_holder", lambda log, cancelled=None: False)
    app = App(root)
    monkeypatch.setattr(app, "_ask_remove_holder", lambda: "go")
    monkeypatch.setattr(app, "_offer_calibration", lambda: "calibrate")
    monkeypatch.setattr(app, "_tell_insert_holder", lambda: None)
    monkeypatch.setattr(app, "_ask_no_holder", lambda: False)
    ran = []
    monkeypatch.setattr(app, "_acquire", lambda: ran.append(1))
    app._scan()
    _pump(app, root, lambda: not app.busy and not app.q.qsize())
    root.update()
    assert events == [] and ran == []


def test_gui_scan_one_frame_passes_only_that_frame(root, monkeypatch):
    from filmscan.gui_tk import App
    app = App(root)
    app.calib.set(False)
    seen = []
    monkeypatch.setattr(app, "_acquire", lambda: (seen.append(app._extra_args()), setattr(app, "_single", None)))
    app.single_frame.set("4")
    app.replace.set(True)
    app.scan_mode.set("single")
    app._update_mode()
    assert app.btn_scan.cget("text") == "Scan frame 4"
    app._scan()
    _pump(app, root, lambda: len(seen) == 1)
    a = seen[0]
    assert a[a.index("--frames") + 1] == "4-4" and "--replace" in a
    app.scan_mode.set("strip")
    app._update_mode()
    assert app.btn_scan.cget("text") == "Scan strip"
    app._scan()
    _pump(app, root, lambda: len(seen) == 2)
    a = seen[1]
    assert a[a.index("--frames") + 1] == "6" and "--replace" not in a


def test_gui_after_calibration_nothing_happens_until_scan(root, monkeypatch):
    import filmscan.gui_tk as g
    events = []
    monkeypatch.setattr(g, "make_keepalive", lambda log: events.append("ka"))
    monkeypatch.setattr(g, "run_backend_calibration", lambda log, cancelled=None: events.append("cal"))
    monkeypatch.setattr(g, "check_holder", lambda log, cancelled=None: events.append("check") or True)
    app = g.App(root)
    monkeypatch.setattr(app, "_ask_remove_holder", lambda: "go")
    monkeypatch.setattr(app, "_tell_insert_holder", lambda: events.append("insert"))
    monkeypatch.setattr(app, "_tell_ready", lambda: events.append("ready"))
    app._calibrate()
    _pump(app, root, lambda: not app.busy and "ready" in events)
    for _ in range(5):
        root.update()
    assert events == ["cal", "ready"] and "Calibrated" in app.cal_status.get()


def test_gui_window_is_capped_to_the_screen(root):
    from filmscan.gui_tk import fit_size, fit_to_screen, MIN_WINDOW
    assert fit_size((1100, 820), 1920, 1080) == (1100, 820)
    assert fit_size((1100, 820), 1366, 768) == (1100, 688)
    assert fit_size((1100, 820), 800, 600)[0] <= 720
    w, h = fit_to_screen(root)
    assert w <= root.winfo_screenwidth() and h <= root.winfo_screenheight()
    assert root.minsize()[0] <= MIN_WINDOW[0] and root.minsize()[1] <= MIN_WINDOW[1]


def test_gui_ctrl_c_and_ctrl_q_close_the_window(root):
    import os, signal
    import filmscan.gui_tk as g
    app = g.App(root)
    closed = []
    app._close = lambda: closed.append(1)
    old = signal.getsignal(signal.SIGINT)
    try:
        g.install_sigint(root, app)
        os.kill(os.getpid(), signal.SIGINT)
        for _ in range(40):
            root.update()
            import time; time.sleep(0.02)
            if closed:
                break
    finally:
        signal.signal(signal.SIGINT, old)
    assert closed == [1]
    assert root.bind_all("<Control-q>")


def test_stop_worker_cancels_and_waits():
    import threading
    from filmscan.guicommon import stop_worker
    cancel = threading.Event()
    done = []
    t = threading.Thread(target=lambda: (cancel.wait(5), done.append(1)))
    t.start()
    assert stop_worker(t, cancel, wait=5) and done == [1]
    assert stop_worker(None, cancel)
