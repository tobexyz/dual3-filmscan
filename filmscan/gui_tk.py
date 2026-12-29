"""Tk front end for filmscan: scan or load, check thumbnails, rotate, save.

Tkinter ships with Python (no extra install beyond the distribution's
python3-tk package) and is GPL compatible. All logic lives in `session`;
this module only builds widgets and runs the work in a background thread.
"""
from __future__ import annotations

import queue
import sys
import time
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from PIL import Image, ImageTk

from . import cli as _cli
from . import device
from .guicommon import (ADJUST_NULLABLE, ADJUST_SPECS, CAL_INSERT_TEXT, CAL_NOHOLDER_TEXT, check_holder, CAL_REMOVE_TEXT, CAL_OFFER_TEXT, CAL_READY_TEXT, CAL_REMOVE_TITLE, stop_worker, FILMS,
                        GUIDE, GUIDE_TITLE, SETTLE_SECONDS, find_scanner, make_keepalive, run_backend_calibration,
                        scan_args)
from .pipeline import Adjust
from .session import Session

THUMB = 240


class ViewerWindow(tk.Toplevel):
    """Full-screen picture: click toggles fit / 100 %, drag pans, Esc closes."""

    def __init__(self, master, image: Image.Image, title: str) -> None:
        super().__init__(master)
        self.title(title + " (click: fit / 100 %, drag: pan, Esc: close)")
        try:
            self.attributes("-fullscreen", True)
        except tk.TclError:
            pass
        self.image = image
        self.zoom100 = False
        self.canvas = tk.Canvas(self, bg="#111", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.photo = None
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.focus_set()
        self._moved = False

    def _draw(self) -> None:
        self.canvas.delete("all")
        im = self.image
        if not self.zoom100:
            w, h = max(self.canvas.winfo_width(), 2), max(self.canvas.winfo_height(), 2)
            k = min(w / im.width, h / im.height)
            im = im.resize((max(int(im.width * k), 1), max(int(im.height * k), 1)), Image.LANCZOS)
            self.canvas.create_image(w // 2, h // 2, image=(self._keep(im)))
            self.canvas.configure(scrollregion=(0, 0, w, h))
        else:
            self.canvas.create_image(0, 0, anchor="nw", image=self._keep(im))
            self.canvas.configure(scrollregion=(0, 0, im.width, im.height))

    def _keep(self, im: Image.Image):
        self.photo = ImageTk.PhotoImage(im)
        return self.photo

    def _press(self, e) -> None:
        self._moved = False
        self.canvas.scan_mark(e.x, e.y)

    def _drag(self, e) -> None:
        self._moved = True
        if self.zoom100:
            self.canvas.scan_dragto(e.x, e.y, gain=1)

    def _release(self, _e) -> None:
        if not self._moved:
            self.zoom100 = not self.zoom100
            self._draw()


MIN_WINDOW = (900, 600)
DEFAULT_WINDOW = (1100, 820)
SCREEN_MARGIN = 80     # title bar, panels and window decorations stay reachable


def fit_size(want: tuple[int, int], screen_w: int, screen_h: int) -> tuple[int, int]:
    """`want`, but never larger than the screen (minus a margin for panels/decorations)."""
    return (max(min(want[0], screen_w - SCREEN_MARGIN), 320),
            max(min(want[1], screen_h - SCREEN_MARGIN), 240))


def fit_to_screen(root: tk.Tk, want: tuple[int, int] = DEFAULT_WINDOW) -> tuple[int, int]:
    """Small minimum size, size capped to the screen, window centred."""
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    w, h = fit_size(want, sw, sh)
    root.minsize(min(MIN_WINDOW[0], w), min(MIN_WINDOW[1], h))
    root.geometry(f"{w}x{h}+{max((sw - w) // 2, 0)}+{max((sh - h) // 3, 0)}")
    return w, h


class App(ttk.Frame):
    def __init__(self, master: tk.Tk) -> None:
        super().__init__(master, padding=8)
        self.master = master
        self.session = Session()
        self.q: queue.Queue[Callable[[], None]] = queue.Queue()
        self.busy = False
        self.calibrated = False   # calibrated or skipped in this session
        self._calibrated_at: float | None = None
        self.cancel = threading.Event()
        self.pnm_files: list[str] = []
        self.photos: list[ImageTk.PhotoImage] = []
        self.pack(fill="both", expand=True)
        self._build()
        master.protocol("WM_DELETE_WINDOW", self._close)
        master.bind_all("<Control-q>", lambda _e: self._close())
        self._thread: threading.Thread | None = None
        self._sigint = False
        self.after(100, self._poll)

    # -- widgets ---------------------------------------------------------
    def _build(self) -> None:
        self.film = tk.StringVar(value="Colour negative")
        self.frames = tk.StringVar(value="6")
        self.outdir = tk.StringVar(value=str(Path.home() / "filmscan"))
        self.name = tk.StringVar(value="strip")
        self.start = tk.StringVar(value="")
        self.overwrite = tk.BooleanVar(value=False)
        self.single_frame = tk.StringVar(value="1")
        self.replace = tk.BooleanVar(value=False)
        self._single: int | None = None
        self.quality = tk.IntVar(value=95)
        self.keep_raw = tk.BooleanVar(value=True)
        self.tiff16 = tk.BooleanVar(value=True)
        self.autofocus = tk.BooleanVar(value=True)
        self.autofocus_each = tk.BooleanVar(value=False)
        self.sixteen = tk.BooleanVar(value=True)
        self.focus = tk.StringVar(value="")
        self.resolution = tk.StringVar(value="2820")
        self.calib = tk.BooleanVar(value=True)
        self.flip = tk.BooleanVar(value=False)
        self.rotate180 = tk.BooleanVar(value=True)
        self.dust_global = tk.DoubleVar(value=0.0)
        self.scanner = tk.StringVar(value="not checked yet")
        self.cal_status = tk.StringVar(value="")
        self.status = tk.StringVar(value="Ready.")

        f = ttk.LabelFrame(self, text="Settings", padding=6)
        f.pack(fill="x")
        f.columnconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)

        def box(title: str, row: int, col: int, span: int = 1) -> ttk.LabelFrame:
            lf = ttk.LabelFrame(f, text=title, padding=6)
            lf.grid(row=row, column=col, columnspan=span, sticky="nsew", padx=3, pady=3)
            return lf

        sc = box("Scanner", 0, 0, 2)
        txt = ttk.Frame(sc)
        txt.pack(side="left", fill="x", expand=True)
        ttk.Label(txt, textvariable=self.scanner, wraplength=640, justify="left").pack(anchor="w")
        ttk.Label(txt, textvariable=self.cal_status, wraplength=640, justify="left",
                  font=("TkDefaultFont", 9, "bold")).pack(anchor="w")
        self.btn_calibrate = ttk.Button(sc, text="Calibrate scanner", command=self._calibrate)
        self.btn_calibrate.pack(side="right")
        self.btn_refresh = ttk.Button(sc, text="Refresh", command=self._refresh_device)
        self.btn_refresh.pack(side="right", padx=4)

        fl = box("Film", 1, 0)
        ttk.Label(fl, text="Type").grid(row=0, column=0, sticky="w")
        ttk.Combobox(fl, textvariable=self.film, values=list(FILMS), state="readonly",
                     width=16).grid(row=0, column=1, sticky="w")
        self.scan_mode = tk.StringVar(value="strip")
        ttk.Radiobutton(fl, text="Whole strip", variable=self.scan_mode, value="strip",
                        command=self._update_mode).grid(row=1, column=0, sticky="w")
        self.frames_entry = ttk.Entry(fl, textvariable=self.frames, width=10)
        self.frames_entry.grid(row=1, column=1, sticky="w")
        ttk.Label(fl, text="frames (N, 1-4, 2,5)").grid(row=1, column=2, sticky="w", padx=4)
        ttk.Radiobutton(fl, text="Single frame", variable=self.scan_mode, value="single",
                        command=self._update_mode).grid(row=2, column=0, sticky="w")
        self.single_entry = ttk.Spinbox(fl, from_=1, to=36, width=4, textvariable=self.single_frame,
                                        command=self._update_mode)
        self.single_entry.grid(row=2, column=1, sticky="w")
        self.single_frame.trace_add("write", lambda *_: self._update_mode())

        ou = box("Output", 1, 1)
        ttk.Label(ou, text="Folder").grid(row=0, column=0, sticky="w")
        ttk.Entry(ou, textvariable=self.outdir, width=34).grid(row=0, column=1, columnspan=2, sticky="we")
        ttk.Button(ou, text="Browse…", command=self._browse).grid(row=0, column=3, padx=3)
        ttk.Label(ou, text="Prefix").grid(row=1, column=0, sticky="w")
        ttk.Entry(ou, textvariable=self.name, width=14).grid(row=1, column=1, sticky="w")
        ttk.Label(ou, text="First number").grid(row=1, column=2, sticky="e")
        ttk.Entry(ou, textvariable=self.start, width=6).grid(row=1, column=3, sticky="w")
        ttk.Label(ou, text="JPEG quality").grid(row=2, column=0, sticky="w")
        ttk.Spinbox(ou, from_=1, to=100, textvariable=self.quality, width=5).grid(
            row=2, column=1, sticky="w")
        ttk.Checkbutton(ou, text="Keep raw scans", variable=self.keep_raw).grid(
            row=3, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(ou, text="Also 16 bit TIFF", variable=self.tiff16).grid(
            row=3, column=2, columnspan=2, sticky="w")

        qu = box("Scan quality", 2, 0)
        ttk.Label(qu, text="Resolution (dpi)").grid(row=0, column=0, sticky="w")
        ttk.Entry(qu, textvariable=self.resolution, width=7).grid(row=0, column=1, sticky="w")
        ttk.Checkbutton(qu, text="16 bit", variable=self.sixteen,
                        command=lambda: self.tiff16.set(self.tiff16.get() or self.sixteen.get())).grid(
            row=1, column=0, sticky="w")
        ttk.Checkbutton(qu, text="Autofocus", variable=self.autofocus).grid(
            row=1, column=1, sticky="w")
        ttk.Checkbutton(qu, text="Autofocus every frame", variable=self.autofocus_each).grid(
            row=2, column=0, columnspan=2, sticky="w")

        dv = box("Development", 2, 1)
        ttk.Checkbutton(dv, text="Rotate 180°", variable=self.rotate180).grid(
            row=0, column=0, sticky="w")
        ttk.Checkbutton(dv, text="Mirror", variable=self.flip).grid(row=0, column=1, sticky="w")
        ttk.Label(dv, text="Dust removal").grid(row=1, column=0, sticky="w")
        ttk.Spinbox(dv, from_=0.0, to=1.0, increment=0.1, width=5, format="%.2f",
                    textvariable=self.dust_global).grid(row=1, column=1, sticky="w")

        self.adv_open = tk.BooleanVar(value=False)
        self.adv_button = ttk.Checkbutton(f, text="Advanced", variable=self.adv_open,
                                          style="Toolbutton", command=self._toggle_advanced)
        self.adv_button.grid(row=3, column=0, sticky="w", padx=3)
        self.adv_frame = ttk.LabelFrame(f, text="Advanced", padding=6)
        ttk.Label(self.adv_frame, text="Fixed focus").grid(row=0, column=0, sticky="w")
        ttk.Entry(self.adv_frame, textvariable=self.focus, width=7).grid(row=0, column=1, sticky="w")
        ttk.Checkbutton(self.adv_frame, text="Replace existing picture (single frame)",
                        variable=self.replace).grid(row=1, column=0, columnspan=3, sticky="w")
        ttk.Checkbutton(self.adv_frame, text="Allow overwriting files",
                        variable=self.overwrite).grid(row=2, column=0, columnspan=3, sticky="w")
        ttk.Checkbutton(self.adv_frame, text="Offer to calibrate before scanning",
                        variable=self.calib).grid(row=3, column=0, columnspan=3, sticky="w")
        self.soft_init = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.adv_frame, text="Experiment: soft init before every frame",
                        variable=self.soft_init).grid(row=4, column=0, columnspan=3, sticky="w")

        menubar = tk.Menu(self.master)
        self.scanner_menu = tk.Menu(menubar, tearoff=False)
        self.scanner_menu.add_command(label="Upload firmware from file…",
                                      command=self._firmware_file)
        self.scanner_menu.add_command(label="Upload firmware from Minolta software folder…",
                                      command=self._firmware_dir)
        self.scanner_menu.add_command(label="Calibrate…", command=self._calibrate)
        self.scanner_menu.add_command(label="Read raw calibration data (diagnostic)…",
                                      command=self._calibrate_raw)
        self.scanner_menu.add_separator()
        self.scanner_menu.add_command(label="Quit", accelerator="Ctrl+Q", command=self._close)
        menubar.add_cascade(label="Scanner", menu=self.scanner_menu)
        helpmenu = tk.Menu(menubar, tearoff=False)
        helpmenu.add_command(label="Quick guide", command=self._show_guide)
        menubar.add_cascade(label="Help", menu=helpmenu)
        self.master.configure(menu=menubar)

        b = ttk.Frame(self)
        b.pack(fill="x", pady=6)
        self.btn_scan = ttk.Button(b, text="Scan strip", command=self._scan)
        self.btn_scan.pack(side="left")
        self._update_mode()
        self.btn_load = ttk.Button(b, text="Open raw PNM files…", command=self._load)
        self.btn_load.pack(side="left", padx=6)
        self.btn_cancel = ttk.Button(b, text="Cancel", command=self.cancel.set,
                                     state="disabled")
        self.btn_cancel.pack(side="left")
        self.btn_save = ttk.Button(b, text="Save JPEGs", command=self._save,
                                   state="disabled")
        self.btn_save.pack(side="right")

        self.canvas = tk.Canvas(self, height=THUMB + 70, highlightthickness=0)
        sb = ttk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(xscrollcommand=sb.set)
        self.canvas.pack(fill="both", expand=True)
        sb.pack(fill="x")
        self.strip = ttk.Frame(self.canvas)
        self.canvas.create_window((0, 0), window=self.strip, anchor="nw")
        self.strip.bind("<Configure>", lambda e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))

        self._build_adjust_panel()

        self.progress = ttk.Progressbar(self, mode="indeterminate")
        self.progress.pack(fill="x", pady=(6, 0))
        ttk.Label(self, textvariable=self.status).pack(fill="x")
        self.log = tk.Text(self, height=7, state="disabled")
        self.log.pack(fill="x")

    # -- manual adjustments (sliders for the selected frame) ----------------
    def _build_adjust_panel(self) -> None:
        self.sel: int | None = None
        self.cells: dict[int, ttk.Label] = {}
        self.adj_title = tk.StringVar(value="Adjust frame: click a thumbnail to select it")
        box = ttk.LabelFrame(self, padding=4)
        box.configure(labelwidget=ttk.Label(box, textvariable=self.adj_title))
        box.pack(fill="x", pady=4)
        self.adj_vars: dict[str, tk.DoubleVar] = {}
        self.adj_scales: list[ttk.Scale] = []
        self.adj_spec = {k: (lo, hi, d, sc) for k, _, lo, hi, d, sc in ADJUST_SPECS}
        for i, (key, label, lo, hi, dflt, sc) in enumerate(ADJUST_SPECS):
            r, c = divmod(i, 2)
            ttk.Label(box, text=label).grid(row=r, column=c * 3, sticky="w", padx=(0, 4))
            var = tk.DoubleVar(value=dflt / sc)
            s = ttk.Scale(box, from_=lo / sc, to=hi / sc, variable=var, length=170,
                          command=lambda _v: self._adjust_changed())
            s.bind("<Double-Button-1>", lambda _e, k=key: self._adjust_default(k))
            s.grid(row=r, column=c * 3 + 1, padx=4)
            val = ttk.Label(box, width=5, text=f"{dflt / sc:.2f}")
            val.grid(row=r, column=c * 3 + 2, padx=(0, 12))
            self.adj_vars[key] = var
            self.adj_scales.append(s)
            setattr(self, "_val_" + key, val)
        btns = ttk.Frame(box)
        btns.grid(row=(len(ADJUST_SPECS) + 1) // 2, column=0, columnspan=6, sticky="w", pady=4)
        self.btn_adj_reset = ttk.Button(btns, text="Reset frame", command=self._adjust_reset)
        self.btn_adj_all = ttk.Button(btns, text="Apply to all frames", command=self._adjust_all)
        self.btn_view = ttk.Button(btns, text="View full size", command=self._open_viewer)
        self.btn_adj_reset.pack(side="left")
        self.btn_adj_all.pack(side="left", padx=6)
        self.btn_view.pack(side="left")
        self._adj_job = None
        self._set_adjust_enabled()

    def _dust_value(self) -> float:
        try:
            return min(max(float(self.dust_global.get()), 0.0), 1.0)
        except (tk.TclError, ValueError):
            return 0.0

    def _default(self, key: str) -> float:
        lo, hi, d, sc = self.adj_spec[key]
        return round(self._dust_value() * sc) / sc if key == "dust" else d / sc

    def _set_adjust_enabled(self) -> None:
        on = not self.busy and self.sel is not None
        for w in (*self.adj_scales, self.btn_adj_reset, self.btn_adj_all, self.btn_view):
            w.state(["!disabled"] if on else ["disabled"])

    def _select_frame(self, n: int) -> None:
        self.sel = n
        self.adj_title.set(f"Adjust frame {n} (double-click a slider to reset it; Save JPEGs applies)")
        a = self.session.get_adjust(n)
        for key, var in self.adj_vars.items():
            lo, hi, d, sc = self.adj_spec[key]
            v = getattr(a, key)
            var.set(self._default(key) if v is None else v)
            getattr(self, "_val_" + key).configure(text=f"{var.get():.2f}")
        for m, lab in self.cells.items():
            lab.configure(relief="solid" if m == n else "flat", borderwidth=2 if m == n else 0)
        self._set_adjust_enabled()

    def _adjust_from_vars(self) -> Adjust:
        v = {}
        for key, var in self.adj_vars.items():
            lo, hi, d, sc = self.adj_spec[key]
            val = round(var.get() * sc) / sc
            v[key] = (None if key in ADJUST_NULLABLE
                      and round(val * sc) == round(self._default(key) * sc) else val)
        return Adjust(**v)

    def _adjust_changed(self) -> None:
        if self.busy or self.sel is None:
            return
        for key, var in self.adj_vars.items():
            getattr(self, "_val_" + key).configure(text=f"{var.get():.2f}")
        self.session.set_adjust(self.sel, self._adjust_from_vars())
        if self._adj_job is not None:
            self.after_cancel(self._adj_job)
        self._adj_job = self.after(120, self._adjust_live)

    def _open_viewer(self) -> None:
        """Full-screen view with all corrections: click toggles fit / 100 %, Esc closes."""
        n = self.sel
        if self.busy or n is None:
            return
        try:
            self.session.set_options(self._extra_args())
            path = self.session.render_full(n)
            im = Image.open(path)
            im.load()
        except Exception as exc:    # e.g. the raw scan is gone: a message, never a traceback
            self._append(f"error: {exc}")
            messagebox.showwarning("filmscan", str(exc))
            return
        ViewerWindow(self.master, im, f"Frame {n}")

    def _adjust_live(self) -> None:
        self._adj_job = None
        n = self.sel
        if self.busy or n is None or n not in self.cells:
            return
        self.session.set_options(self._extra_args())
        try:
            im = Image.fromarray(self.session.adjusted_preview(n))
        except Exception as exc:    # raw gone: say so, do not raise inside a slider callback
            self._append(f"error: {exc}")
            return
        im.thumbnail((THUMB, THUMB))
        ph = ImageTk.PhotoImage(im)
        self.photos.append(ph)
        self.cells[n].configure(image=ph)

    def _adjust_default(self, key: str) -> None:
        self.adj_vars[key].set(self._default(key))
        self._adjust_changed()

    def _adjust_reset(self) -> None:
        if self.sel is None or self.busy:
            return
        self.session.set_adjust(self.sel, Adjust())
        self._select_frame(self.sel)
        self._adjust_live()

    def _adjust_all(self) -> None:
        if self.sel is None or self.busy:
            return
        a = self.session.get_adjust(self.sel)
        for m, _ in self.session.inputs:
            self.session.set_adjust(m, a)
        self._append("adjustments applied to all frames; Save JPEGs writes them")
        self._redevelop()

    # -- helpers ---------------------------------------------------------
    def _browse(self) -> None:
        d = filedialog.askdirectory(initialdir=self.outdir.get() or str(Path.home()))
        if d:
            self.outdir.set(d)

    def _log(self, msg: str) -> None:
        self.q.put(lambda: self._append(msg))

    def _append(self, msg: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", msg + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")
        self.status.set(msg)

    def _poll(self) -> None:
        try:
            while True:
                self.q.get_nowait()()
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        for w in (self.btn_calibrate, self.btn_refresh, self.btn_scan, self.btn_load):
            w.configure(state="disabled" if busy else "normal")
        self.btn_cancel.configure(state="normal" if busy else "disabled")
        self.btn_refresh.configure(state="disabled" if busy else "normal")
        for i in range(4):
            self.scanner_menu.entryconfigure(i, state="disabled" if busy else "normal")
        self.btn_save.configure(
            state="normal" if (not busy and self.session.inputs) else "disabled")
        if hasattr(self, "adj_scales"):
            self._set_adjust_enabled()
        (self.progress.start if busy else self.progress.stop)()

    def _run(self, work: Callable[[], None], done: Callable[[], None]) -> None:
        self._set_busy(True)
        self.cancel.clear()

        def target() -> None:
            try:
                work()
                self.q.put(done)
            except Exception as exc:  # shown to the user, not swallowed
                msg = str(exc)
                self.q.put(lambda: self._error(msg))
            finally:
                self.q.put(lambda: self._set_busy(False))

        self._thread = threading.Thread(target=target, daemon=True)
        self._thread.start()

    def _error(self, msg: str) -> None:
        self._append(f"error: {msg}")
        messagebox.showerror("filmscan", msg)

    def _extra_args(self) -> list[str]:
        single = self._single
        return scan_args(self.film.get(), f"{single}-{single}" if single else self.frames.get(),
                         self.quality.get(),
                         self.name.get(), self.start.get(), self.overwrite.get(),
                         self.keep_raw.get(), self.tiff16.get(),
                         self.autofocus.get(), self.autofocus_each.get(), self.rotate180.get(), self._dust_value(), self.pnm_files, self.flip.get(),
                         self.sixteen.get(), self.focus.get(), self.resolution.get(),
                         bool(single) and self.replace.get(), self.soft_init.get())

    # -- actions ---------------------------------------------------------
    def _update_mode(self) -> None:
        single = self.scan_mode.get() == "single"
        self.frames_entry.configure(state="disabled" if single else "normal")
        self.single_entry.configure(state="normal" if single else "disabled")
        self.btn_scan.configure(text=f"Scan frame {self.single_frame.get() or '?'}" if single
                                else "Scan strip")

    def _toggle_advanced(self) -> None:
        if self.adv_open.get():
            self.adv_frame.grid(row=4, column=0, columnspan=2, sticky="we", padx=3, pady=3)
        else:
            self.adv_frame.grid_forget()

    def _scan(self) -> None:
        self._single = None
        if self.scan_mode.get() == "single":
            try:
                self._single = int(self.single_frame.get())
                if self._single < 1:
                    raise ValueError
            except ValueError:
                self._single = None
                self._error("Frame no. must be a number from 1")
                return
        self.pnm_files = []
        if self.calib.get() and not self.calibrated:
            choice = self._offer_calibration()
            if choice == "cancel":
                self._single = None
                return
            if choice == "calibrate":
                self._calibration_flow(self._check_and_acquire, ask_insert=True)
                return
        self._check_and_acquire()

    def _check_and_acquire(self) -> None:
        """Strip/frame scans only start after the unit has seen the holder."""
        self._verify_holder(self._acquire)

    def _offer_calibration(self) -> str:
        """'calibrate', 'scan' (without calibrating) or 'cancel'."""
        ans = messagebox.askyesnocancel(
            CAL_REMOVE_TITLE, CAL_OFFER_TEXT + "\n\nYes: calibrate now. No: scan without calibrating.")
        return "cancel" if ans is None else "calibrate" if ans else "scan"

    def _load(self) -> None:
        self._single = None
        files = filedialog.askopenfilenames(
            title="Raw scanner PNM files (frame order)",
            filetypes=[("PNM", "*.pnm *.ppm"), ("All files", "*")])
        if files:
            self.pnm_files = list(files)
            self._acquire()

    def _acquire(self) -> None:
        self._stop_keepalive()
        self.cal_status.set("")
        extra = self._extra_args()
        self._single = None
        out = Path(self.outdir.get()).expanduser()
        for w in self.strip.winfo_children():
            w.destroy()
        self.photos = []
        self.cells = {}

        def work() -> None:
            self.session.acquire(extra, self._log, self.cancel.is_set, out,
                                 on_preview=self._live_thumb)
            self._log("developing preview…")
            self.session.preview(self._log)

        self._run(work, self._show_thumbs)

    def _add_cell(self, n: int, path: Path) -> None:
        im = Image.open(path)
        im.thumbnail((THUMB, THUMB))
        ph = ImageTk.PhotoImage(im)
        self.photos.append(ph)
        cell = ttk.Frame(self.strip, padding=4)
        cell.pack(side="left")
        lab = ttk.Label(cell, image=ph)
        lab.pack()
        lab.bind("<Button-1>", lambda _e, n=n: self._select_frame(n))
        lab.bind("<Double-Button-1>", lambda _e, n=n: (self._select_frame(n), self._open_viewer()))
        self.cells[n] = lab
        ttk.Label(cell, text=f"Frame {n}").pack()
        row = ttk.Frame(cell)
        row.pack()
        for text, deg in (("⟲", 270), ("⟳", 90), ("180°", 180)):
            ttk.Button(row, text=text, width=4,
                       command=lambda n=n, d=deg: self._rotate(n, d)).pack(side="left")
        ttk.Button(row, text="⇋", width=3,
                   command=lambda n=n: self._flip(n)).pack(side="left")

    def _live_thumb(self, n: int) -> None:
        """Called from the scan thread: show the frame as soon as it is scanned."""
        path = self.session.previews[n]
        self.q.put(lambda: (self._add_cell(n, path),
                            self._append(f"frame {n} is ready to inspect (quick preview)")))

    def _show_thumbs(self) -> None:
        for w in self.strip.winfo_children():
            w.destroy()
        self.photos = []
        self.cells = {}
        for n, path in self.session.previews.items():
            self._add_cell(n, path)
        if self.sel in self.cells:
            self._select_frame(self.sel)
        else:
            self.sel = None
            self._set_adjust_enabled()
        self._append(f"{len(self.session.previews)} frame(s) ready. Raw scans are already in "
                     f"{Path(self.outdir.get()) / 'raw'}; rotate/flip if needed, then press Save JPEGs. "
                     "Next film: take the holder out, insert the next one, press Scan strip "
                     "(the scanner is woken with a plain open first).")
        if self.session.problems:
            msg = "\n\n".join(self.session.problems)
            self.session.problems = []
            self._append("error: " + msg)
            left = self.session.unscanned
            if left:
                self.frames.set(_cli.format_frames(left))
                self.calibrated = False
                self._append(f"Frames field set to the missing frames ({self.frames.get()}); "
                             "restart the scanner, then press Scan strip again.")
            messagebox.showerror("filmscan: scan problem", msg)

    def _rotate(self, frame: int, degrees: int) -> None:
        if self.busy:
            return
        self.session.rotate(frame, degrees)
        self._redevelop()

    def _flip(self, frame: int) -> None:
        if self.busy:
            return
        self.session.flip(frame)
        self._redevelop()

    def _redevelop(self) -> None:
        extra = self._extra_args()

        def work() -> None:
            self.session.set_options(extra)
            self.session.preview(self._log)

        self._run(work, self._show_thumbs)

    def _save(self) -> None:
        out = Path(self.outdir.get()).expanduser()

        extra = self._extra_args()
        name = self.name.get()

        def work() -> None:
            self.session.set_options(extra)
            files = self.session.save(out, name, self._log)
            self._log(f"saved {len(files)} JPEG(s) to {out}")

        self._run(work, lambda: None)

    # -- scanner maintenance (filmscan.device) ---------------------------
    def _firmware_file(self) -> None:
        path = filedialog.askopenfilename(
            title="DS_Dual3.BIN or a vendor file containing it")
        if path:
            self._upload_firmware(path)

    def _firmware_dir(self) -> None:
        path = filedialog.askdirectory(
            title="Folder of the Minolta software (searched for DS_Dual3.BIN)")
        if path:
            self._upload_firmware(path)

    def _upload_firmware(self, path: str) -> None:
        self._stop_keepalive()
        self._run(lambda: device.upload_firmware(Path(path), self._log, cancelled=self.cancel.is_set),
                  lambda: self._append("firmware upload finished."))

    def _show_guide(self) -> None:
        win = tk.Toplevel(self.master)
        win.title(GUIDE_TITLE)
        text = tk.Text(win, width=80, height=28, wrap="word")
        text.insert("1.0", GUIDE)
        text.configure(state="disabled")
        text.pack(fill="both", expand=True)
        ttk.Button(win, text="Close", command=win.destroy).pack(pady=6)

    def _ask_remove_holder(self) -> str:
        """'go', 'skip' or 'cancel'."""
        ans = messagebox.askyesnocancel(
            CAL_REMOVE_TITLE,
            CAL_REMOVE_TEXT + "\n\nYes: calibrate.  No: skip calibration.  Cancel: stop.")
        return "cancel" if ans is None else "go" if ans else "skip"

    def _tell_insert_holder(self) -> None:
        messagebox.showinfo(CAL_REMOVE_TITLE, CAL_INSERT_TEXT)

    def _ask_no_holder(self) -> bool:
        return messagebox.askretrycancel(CAL_REMOVE_TITLE, CAL_NOHOLDER_TEXT)

    def _verify_holder(self, then: Callable[[], None]) -> None:
        """Look whether the unit really sees the holder before keep-alive pings, the settle
        time and the scan (a scan without a holder hangs the unit)."""
        state: list = []

        def work() -> None:
            self._log("checking that the film holder is detected …")
            state.append(check_holder(self._log, self.cancel.is_set))

        def done() -> None:
            if state and state[0] is False:
                self._append("no film holder detected")
                if self._ask_no_holder():
                    self.q.put(lambda: self._verify_holder(then))
                return
            self._append("film holder detected" if state and state[0] else
                         "holder check: unknown, continuing")
            self.q.put(lambda: self._settle_remaining(then))

        self._run(work, done)

    def _calibrate(self) -> None:
        self._calibration_flow(self._ready_hint)

    def _calibrate_raw(self) -> None:
        """Diagnostic: the libusb helper that reads and prints the raw data."""
        self._calibration_flow(self._ready_hint, raw=True)

    def _calibration_flow(self, then: Callable[[], None], raw: bool = False,
                          ask_insert: bool = False) -> None:
        self._stop_keepalive()
        """Ask to remove the holder, read the calibration data, ask to insert
        the holder again; then call `then`."""
        ans = self._ask_remove_holder()
        if ans == "cancel":
            return
        if ans == "skip":
            self.calibrated = True
            self._calibrated_at = None
            self._append("calibration skipped")
            then()
            return

        def done() -> None:
            self.calibrated = True
            self._append("calibration data read.")
            if ask_insert:      # started from Scan: the holder has to go in before it can scan
                self._tell_insert_holder()
            self._calibrated_at = time.monotonic()
            self.q.put(then)    # after the busy flag has been cleared

        if raw:
            work = lambda: device.read_calibration(self._log, cancelled=self.cancel.is_set)  # noqa: E731
        else:
            work = lambda: run_backend_calibration(self._log, self.cancel.is_set)  # noqa: E731
        self._run(work, done)

    def _refresh_device(self, then: Callable[[], None] = lambda: None) -> None:
        self._stop_keepalive()
        self.scanner.set("looking for the scanner …")
        result: list[str] = []

        def done() -> None:
            self.scanner.set(result[0])
            self._append(f"scanner: {result[0]}")
            self.q.put(then)

        self._run(lambda: result.append(find_scanner()), done)

    # -- keep the scanner awake while filmscan idles (it sleeps after ~40 s) ---
    def _start_keepalive(self) -> None:
        self._stop_keepalive()
        self.keepalive = make_keepalive(self._log)
        self.keepalive.start()

    def _stop_keepalive(self) -> None:
        ka = getattr(self, "keepalive", None)
        if ka is not None:
            ka.stop()
            self.keepalive = None

    def _ready_hint(self) -> None:
        """No dialog: a status line, the window stays usable for the settings."""
        msg = "Calibrated. Insert the holder, then press Scan."
        self.cal_status.set(msg)
        self._append(msg)
        self._tell_ready()

    def _tell_ready(self) -> None:
        messagebox.showinfo(CAL_REMOVE_TITLE, CAL_READY_TEXT)

    def _settle_remaining(self, then: Callable[[], None]) -> None:
        """The unit needs SETTLE_SECONDS after the calibration (proven sequence); whatever is
        left of it is waited here, with keep-alive pings, now that the holder is known to be in."""
        at = self._calibrated_at
        left = SETTLE_SECONDS - (time.monotonic() - at) if at is not None else 0
        if left <= 0:
            then()
            return
        self._start_keepalive()
        self._settle(then, left)

    def _settle(self, then: Callable[[], None], seconds: float | None = None) -> None:
        """Give the unit time after calibration and holder (proven sequence)."""
        secs = SETTLE_SECONDS if seconds is None else seconds

        def work() -> None:
            self._log(f"waiting {secs:.0f} s for the unit to settle")
            _cli.sleep_cancellable(secs, self.cancel.is_set)

        self._run(work, lambda: self.q.put(then))

    def startup_check(self) -> None:
        """Called once after the window is shown."""
        def hint() -> None:
            if not self.calibrated and not self.busy:
                self._append("The scanner is not calibrated yet. Change the settings, then press "
                             "Scan (it offers to calibrate) or press 'Calibrate scanner' first.")

        self._refresh_device(hint)

    def _close(self) -> None:
        self._stop_keepalive()
        stop_worker(self._thread, self.cancel, self._append)
        self.session.close()
        self.master.destroy()


def install_sigint(root: tk.Tk, app: "App") -> None:
    """Ctrl+C in the terminal closes the GUI: the handler only sets a flag, a timer in the Tk
    loop (which also lets the interpreter run the handler) does the closing."""
    import signal

    def poll() -> None:
        if app._sigint:
            app._close()
        else:
            root.after(200, poll)

    def handler(*_a) -> None:
        app._sigint = True

    signal.signal(signal.SIGINT, handler)
    root.after(200, poll)


def main(argv: list[str] | None = None) -> int:
    root = tk.Tk()
    root.title("filmscan — Minolta Dimage Scan Dual III")
    app = App(root)
    fit_to_screen(root)
    root.after(300, app.startup_check)
    install_sigint(root, app)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
