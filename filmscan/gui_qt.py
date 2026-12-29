"""Qt (PySide6) front end for filmscan.

Same features as the Tk fallback (gui_tk): all logic is in `session`; this
module builds widgets and runs the work in a background thread. Qt widgets
are only touched from the GUI thread: the worker talks to it via signals.
"""
from __future__ import annotations

import sys
import time
import threading
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QPoint, QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QImage, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDoubleSpinBox, QGridLayout, QScrollArea, QSlider, QDialogButtonBox, QComboBox, QFileDialog, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QListView, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QRadioButton, QToolButton, QFrame,
    QSizePolicy, QSpinBox, QSplitter, QVBoxLayout, QWidget)

from . import cli as _cli
from . import device
from .guicommon import (CAL_INSERT_BUTTON, CAL_INSERT_TEXT, CAL_NOHOLDER_TEXT, check_holder, CAL_REMOVE_TEXT, CAL_OFFER_TEXT, CAL_READY_TEXT, CAL_REMOVE_TITLE, stop_worker, FILMS,
                        GUIDE, GUIDE_TITLE, SETTLE_SECONDS, find_scanner,
                        make_keepalive, run_backend_calibration, scan_args)
from .pipeline import Adjust
from .session import Session

THUMB = 150


class Worker(QObject):
    """Runs `work` in a thread; reports through signals (queued to the GUI)."""
    thread: threading.Thread | None = None
    log = Signal(str)
    finished = Signal()
    failed = Signal(str)
    frame_ready = Signal(int)   # a frame was scanned and its quick preview exists

    def start(self, work: Callable[[], None]) -> None:
        def target() -> None:
            try:
                work()
            except Exception as exc:  # shown to the user, not swallowed
                self.failed.emit(str(exc))
            else:
                self.finished.emit()
        self.thread = threading.Thread(target=target, daemon=True)
        self.thread.start()


class PreviewLabel(QLabel):
    """Shows a pixmap scaled to the available space, keeping the aspect."""

    def __init__(self) -> None:
        super().__init__("Scan a strip or open raw PNM files.")
        self._pix: QPixmap | None = None
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(320, 320)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)

    def set_pixmap(self, pix: QPixmap | None) -> None:
        self._pix = pix
        self._rescale()

    def _rescale(self) -> None:
        if self._pix is None or self._pix.isNull():
            self.setPixmap(QPixmap())
            return
        self.setPixmap(self._pix.scaled(self.size(), Qt.KeepAspectRatio,
                                        Qt.SmoothTransformation))

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._rescale()

    clicked = Signal()

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.LeftButton and self._pix is not None and not self._pix.isNull():
            self.clicked.emit()
        super().mousePressEvent(ev)


class ImageViewer(QDialog):
    """Full-screen view of a picture: click toggles fit / 100 %, wheel zooms, drag pans,
    Esc closes."""

    def __init__(self, parent, pixmap: QPixmap, title: str) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self._pix = pixmap
        self._zoom = 0.0            # 0 = fit to window
        self._press: QPoint | None = None
        self._moved = False
        self.label = QLabel()
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setMouseTracking(True)
        self.scroll = QScrollArea()
        self.scroll.setWidget(self.label)
        self.scroll.setWidgetResizable(False)
        self.scroll.setAlignment(Qt.AlignCenter)
        self.scroll.setStyleSheet("background:#111;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.scroll)
        self.label.installEventFilter(self)
        self.scroll.viewport().installEventFilter(self)
        self.showMaximized()
        QTimer.singleShot(0, self._apply)

    def _fit_zoom(self) -> float:
        vp = self.scroll.viewport().size()
        return min(vp.width() / self._pix.width(), vp.height() / self._pix.height())

    def _apply(self) -> None:
        z = self._zoom or self._fit_zoom()
        size = QSize(max(int(self._pix.width() * z), 1), max(int(self._pix.height() * z), 1))
        self.label.setPixmap(self._pix.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.label.resize(max(size.width(), self.scroll.viewport().width()),
                          max(size.height(), self.scroll.viewport().height()))

    def eventFilter(self, obj, ev):  # noqa: N802
        t = ev.type()
        if t == ev.Type.MouseButtonPress and ev.button() == Qt.LeftButton:
            self._press, self._moved = ev.globalPosition().toPoint(), False
            return True
        if t == ev.Type.MouseMove and self._press is not None:
            d = ev.globalPosition().toPoint() - self._press
            if d.manhattanLength() > 3:
                self._moved = True
                self.scroll.horizontalScrollBar().setValue(
                    self.scroll.horizontalScrollBar().value() - d.x())
                self.scroll.verticalScrollBar().setValue(
                    self.scroll.verticalScrollBar().value() - d.y())
                self._press = ev.globalPosition().toPoint()
            return True
        if t == ev.Type.MouseButtonRelease and self._press is not None:
            self._press = None
            if not self._moved:
                self._zoom = 1.0 if not self._zoom else 0.0      # fit <-> 100 %
                self._apply()
            return True
        if t == ev.Type.Wheel:
            z = self._zoom or self._fit_zoom()
            self._zoom = min(max(z * (1.25 if ev.angleDelta().y() > 0 else 0.8), 0.05), 4.0)
            self._apply()
            return True
        return super().eventFilter(obj, ev)

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        if not self._zoom:
            self._apply()


MIN_WINDOW = (900, 600)
DEFAULT_WINDOW = (1100, 760)
SCREEN_MARGIN = 40     # keep the title bar and the window edges reachable


def _settings() -> QSettings:
    return QSettings("filmscan", "filmscan-gui")


def fit_size(want: tuple[int, int], avail_w: int, avail_h: int) -> tuple[int, int]:
    """`want`, but never larger than the usable screen area (and not below the minimum
    unless the screen itself is smaller)."""
    w = min(max(want[0], MIN_WINDOW[0]), avail_w - SCREEN_MARGIN)
    h = min(max(want[1], MIN_WINDOW[1]), avail_h - SCREEN_MARGIN)
    return max(w, 320), max(h, 240)


class MainWindow(QMainWindow):
    def _fit_to_screen(self) -> None:
        """Restore the remembered size, capped to the screen, and centre the window."""
        st = _settings()
        try:
            want = (int(st.value("width", DEFAULT_WINDOW[0])), int(st.value("height", DEFAULT_WINDOW[1])))
        except (TypeError, ValueError):
            want = DEFAULT_WINDOW
        scr = self.screen() or QApplication.primaryScreen()
        avail = scr.availableGeometry()
        w, h = fit_size(want, avail.width(), avail.height())
        self.setMinimumSize(min(MIN_WINDOW[0], w), min(MIN_WINDOW[1], h))
        self.resize(w, h)
        self.move(avail.x() + (avail.width() - w) // 2, avail.y() + (avail.height() - h) // 2)

    def _remember_size(self) -> None:
        if self.isMaximized() or self.isFullScreen():
            return
        st = _settings()
        st.setValue("width", self.width())
        st.setValue("height", self.height())

    def __init__(self) -> None:
        super().__init__()
        self.calibrated = False   # calibrated or skipped in this session
        self._calibrated_at: float | None = None
        self.setWindowTitle("filmscan — Minolta Dimage Scan Dual III")
        self.session = Session()
        self.busy = False
        self.cancel = threading.Event()
        self.pnm_files: list[str] = []
        self.pixmaps: dict[int, QPixmap] = {}
        self._build()
        self.setMinimumSize(*MIN_WINDOW)
        self._fit_to_screen()

    # -- widgets ---------------------------------------------------------
    def _build(self) -> None:
        self.film = QComboBox()
        self.film.addItems(list(FILMS))
        self.frames = QLineEdit("6")
        self.frames.setToolTip("N, or a list like 1-4 or 2,5")
        self.outdir = QLineEdit(str(Path.home() / "filmscan"))
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        out_row = QHBoxLayout()
        out_row.addWidget(self.outdir)
        out_row.addWidget(browse)
        self.prefix = QLineEdit("strip")
        self.start = QLineEdit()
        self.start.setPlaceholderText("continue after existing files")
        self.quality = QSpinBox()
        self.quality.setRange(1, 100)
        self.quality.setValue(95)
        self.keep_raw = QCheckBox("Keep raw scans")
        self.keep_raw.setChecked(True)
        self.keep_raw.setToolTip("Raw scans are saved to <output>/raw right after each frame")
        self.tiff16 = QCheckBox("Also write 16 bit TIFF")
        self.autofocus = QCheckBox("Autofocus")
        self.autofocus_each = QCheckBox("Autofocus every frame")
        self.autofocus.setChecked(True)
        self.autofocus_each.setToolTip("Off: autofocus on frame 1 only, its focus is reused")
        self.sixteen = QCheckBox("16 bit scan")
        self.sixteen.setChecked(True)
        self.tiff16.setChecked(True)
        self.sixteen.setToolTip("Scan with --mode '16bit Color' (16 bit per channel). "
                                "Also ticks the 16 bit TIFF output.")
        self.sixteen.toggled.connect(lambda on: self.tiff16.setChecked(on or self.tiff16.isChecked()))
        self.focus = QLineEdit()
        self.focus.setPlaceholderText("fixed focus value (e.g. -25); empty = autofocus")
        self.resolution = QLineEdit("2820")
        self.overwrite = QCheckBox("Allow overwriting files")
        self.single_spin = QSpinBox()
        self.single_spin.setRange(1, 36)
        self.single_spin.setToolTip("Frame position in the holder for 'Scan one frame'")
        self.replace_check = QCheckBox("Replace existing picture (single frame)")
        self.replace_check.setToolTip("Off: the new scan gets the next free number and nothing "
                                      "is overwritten. On: it replaces <prefix>_<frame>.")
        self.rotate_check = QCheckBox("Rotate 180°")
        self.rotate_check.setChecked(True)
        self.rotate_check.setToolTip("The strip comes out upside down: rotate all frames by 180°")
        self.dust_spin = QDoubleSpinBox()
        self.dust_spin.setRange(0.0, 1.0)
        self.dust_spin.setSingleStep(0.1)
        self.dust_spin.setDecimals(2)
        self.dust_spin.setToolTip("Dust and scratch removal for all frames (0 = off). The slider "
                                  "below the preview overrides it per frame.")
        self.flip_check = QCheckBox("Mirror")
        self.calib_check = QCheckBox("Offer to calibrate before scanning")
        self.calib_check.setChecked(True)
        self.calib_check.setToolTip("When Scan is pressed and the scanner is not calibrated yet")
        self.flip_check.setChecked(False)

        self.scanner_label = QLabel("not checked yet")
        self.scanner_label.setWordWrap(True)
        self.scanner_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.btn_refresh = QPushButton("Refresh")
        self.btn_refresh.clicked.connect(lambda _checked=False: self._refresh_device())

        # ---- grouped settings ----
        def group(title: str) -> tuple[QGroupBox, QFormLayout]:
            box = QGroupBox(title)
            f = QFormLayout()
            box.setLayout(f)
            return box, f

        self.btn_calibrate = QPushButton("Calibrate scanner")
        self.btn_calibrate.setToolTip("Once after every power-on, with the holder OUT of the scanner")
        self.btn_calibrate.clicked.connect(lambda _=False: self._calibrate())
        self.scanner_label.setMinimumHeight(36)
        sc_box, sc = group("Scanner")
        sc.addRow(self.scanner_label)
        self.cal_status = QLabel("")
        self.cal_status.setWordWrap(True)
        self.cal_status.setStyleSheet("font-weight: bold;")
        sc.addRow(self.cal_status)
        btns = QHBoxLayout()
        btns.addWidget(self.btn_refresh)
        btns.addWidget(self.btn_calibrate)
        sc.addRow(btns)

        # what to scan: one choice decides between strip and single frame
        self.mode_strip = QRadioButton("Whole strip")
        self.mode_single = QRadioButton("Single frame")
        self.mode_strip.setChecked(True)
        self.frames.setToolTip("Number of frames (N), or a list like 1-4 or 2,5")
        self.single_spin.setToolTip("Position of the frame in the holder")
        film_box, fi = group("Film")
        fi.addRow("Type", self.film)
        fi.addRow(self.mode_strip)
        fi.addRow("   Frames", self.frames)
        fi.addRow(self.mode_single)
        fi.addRow("   Frame no.", self.single_spin)

        out_box, ou = group("Output")
        ou.addRow("Folder", out_row)
        ou.addRow("Prefix", self.prefix)
        ou.addRow("First number", self.start)
        ou.addRow("JPEG quality", self.quality)
        ou.addRow(self.keep_raw)
        ou.addRow(self.tiff16)

        q_box, qu = group("Scan quality")
        qu.addRow("Resolution (dpi)", self.resolution)
        qu.addRow(self.sixteen)
        qu.addRow(self.autofocus)
        qu.addRow(self.autofocus_each)

        dev_box, de = group("Development")
        de.addRow(self.rotate_check)
        de.addRow(self.flip_check)
        de.addRow("Dust removal", self.dust_spin)

        # rarely needed options, folded away
        self.adv_toggle = QToolButton()
        self.adv_toggle.setText("Advanced")
        self.adv_toggle.setCheckable(True)
        self.adv_toggle.setArrowType(Qt.RightArrow)
        self.adv_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.adv_toggle.setStyleSheet("QToolButton { border: none; font-weight: bold; }")
        self.adv_box = QGroupBox()
        adv = QFormLayout()
        self.adv_box.setLayout(adv)
        adv.addRow("Fixed focus", self.focus)
        adv.addRow(self.replace_check)
        adv.addRow(self.overwrite)
        adv.addRow(self.calib_check)
        self.soft_init = QCheckBox("Experiment: soft init before every frame")
        self.soft_init.setToolTip("Backend sends SEND 0x92 before each frame (may avoid the random "
                                  "hangs; may cost the calibration). Logged per frame in "
                                  "~/.cache/filmscan/activity.log")
        adv.addRow(self.soft_init)
        self.adv_box.setVisible(False)

        def toggle_adv(on: bool) -> None:
            self.adv_box.setVisible(on)
            self.adv_toggle.setArrowType(Qt.DownArrow if on else Qt.RightArrow)

        self.adv_toggle.toggled.connect(toggle_adv)

        self.btn_scan = QPushButton("Scan strip")
        self.btn_scan.clicked.connect(lambda _=False: self._scan())

        def update_mode() -> None:
            single = self.mode_single.isChecked()
            self.frames.setEnabled(not single)
            self.single_spin.setEnabled(single)
            self.btn_scan.setText(f"Scan frame {self.single_spin.value()}" if single else "Scan strip")

        self._update_mode = update_mode
        self.mode_single.toggled.connect(lambda _on: update_mode())
        self.single_spin.valueChanged.connect(lambda _v: update_mode())
        update_mode()
        self.btn_load = QPushButton("Open raw PNM files…")
        self.btn_load.clicked.connect(self._load)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.cancel.set)
        self.btn_save = QPushButton("Save JPEGs")
        self.btn_save.setEnabled(False)
        self.btn_save.setDefault(True)
        self.btn_save.clicked.connect(self._save)

        settings = QVBoxLayout()
        for w_ in (sc_box, film_box, out_box, q_box, dev_box, self.adv_toggle, self.adv_box):
            settings.addWidget(w_)
        settings.addStretch(1)
        settings_w = QWidget()
        settings_w.setLayout(settings)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(settings_w)

        left = QVBoxLayout()
        left.addWidget(scroll, 1)
        for b in (self.btn_scan, self.btn_load, self.btn_cancel, self.btn_save):
            left.addWidget(b)
        left_w = QWidget()
        left_w.setLayout(left)
        left_w.setMinimumWidth(400)
        left_w.setMaximumWidth(440)

        # preview + rotate buttons + thumbnail strip
        self.preview = PreviewLabel()
        self.preview.setStyleSheet("background:#1e1e1e; color:#aaa; border-radius:6px;")
        self.preview.setToolTip("Click: full-screen view with all corrections")
        self.preview.setCursor(Qt.PointingHandCursor)
        self.preview.clicked.connect(self._open_viewer)
        self.rot_btns = []
        rot = QHBoxLayout()
        for text, deg in (("⟲ 90°", 270), ("⟳ 90°", 90), ("180°", 180)):
            b = QPushButton(text)
            b.setEnabled(False)
            b.clicked.connect(lambda _=False, d=deg: self._rotate_selected(d))
            rot.addWidget(b)
            self.rot_btns.append(b)
        b = QPushButton("⇋ Flip")
        b.setToolTip("Mirror the selected frame left-right (use when text is mirrored)")
        b.setEnabled(False)
        b.clicked.connect(self._flip_selected)
        rot.addWidget(b)
        self.rot_btns.append(b)
        rot.addStretch(1)
        self.frame_label = QLabel("")
        rot.addWidget(self.frame_label)

        self.thumbs = QListWidget()
        self.thumbs.setViewMode(QListView.IconMode)
        self.thumbs.setFlow(QListView.LeftToRight)
        self.thumbs.setWrapping(False)
        self.thumbs.setMovement(QListView.Static)
        self.thumbs.setIconSize(QSize(THUMB, THUMB))
        self.thumbs.setSpacing(6)
        self.thumbs.setFixedHeight(THUMB + 50)
        self.thumbs.currentRowChanged.connect(self._select)

        # manual corrections of the selected frame (live preview from the raw scan)
        self.adj_sliders: dict[str, QSlider] = {}
        adj_grid = QGridLayout()
        specs = [("exposure", "Exposure (EV)", -200, 200, 0, 100),
                 ("brightness", "Brightness", -100, 100, 0, 100),
                 ("contrast", "Contrast", -100, 100, 0, 100),
                 ("warmth", "Warmth (blue ↔ orange)", -100, 100, 0, 100),
                 ("tint", "Tint (magenta ↔ green)", -100, 100, 0, 100),
                 ("headroom", "Highlight headroom", 0, 50, 10, 100),
                 ("dust", "Dust / scratch removal", 0, 100, 0, 100),
                 ("crop_l", "Crop left", 0, 45, 0, 100),
                 ("crop_r", "Crop right", 0, 45, 0, 100),
                 ("crop_t", "Crop top", 0, 45, 0, 100),
                 ("crop_b", "Crop bottom", 0, 45, 0, 100)]
        self.adj_scale = {k: sc for k, _, _, _, _, sc in specs}
        self.adj_default = {k: d for k, _, _, _, d, _ in specs}
        self.dust_spin.valueChanged.connect(self._dust_default_changed)
        self.adj_values: dict[str, QLabel] = {}
        for row, (key, label, lo, hi, dflt, _sc) in enumerate(specs):
            sl = QSlider(Qt.Horizontal)
            sl.setRange(lo, hi)
            sl.setValue(dflt)
            sl.setEnabled(False)
            sl.valueChanged.connect(self._adjust_changed)
            sl.mouseDoubleClickEvent = lambda ev, s=sl, d=dflt: s.setValue(d)
            val = QLabel("")
            val.setMinimumWidth(40)
            adj_grid.addWidget(QLabel(label), row, 0)
            adj_grid.addWidget(sl, row, 1)
            adj_grid.addWidget(val, row, 2)
            self.adj_sliders[key] = sl
            self.adj_values[key] = val
        self.btn_adj_reset = QPushButton("Reset frame")
        self.btn_adj_all = QPushButton("Apply to all frames")
        for b in (self.btn_adj_reset, self.btn_adj_all):
            b.setEnabled(False)
        self.btn_adj_reset.clicked.connect(self._adjust_reset)
        self.btn_adj_all.clicked.connect(self._adjust_all)
        adj_btns = QHBoxLayout()
        adj_btns.addWidget(self.btn_adj_reset)
        adj_btns.addWidget(self.btn_adj_all)
        adj_btns.addStretch(1)
        adj_box = QGroupBox("Adjust selected frame (double-click a slider to reset it; Save JPEGs applies)")
        adj_lay = QVBoxLayout(adj_box)
        adj_lay.addLayout(adj_grid)
        adj_lay.addLayout(adj_btns)
        self._adj_timer = QTimer(self)
        self._adj_timer.setSingleShot(True)
        self._adj_timer.setInterval(120)
        self._adj_timer.timeout.connect(self._adjust_live)

        right = QVBoxLayout()
        right.addWidget(self.preview, 1)
        right.addLayout(rot)
        right.addWidget(adj_box)
        right.addWidget(self.thumbs)
        right_w = QWidget()
        right_w.setLayout(right)

        top = QSplitter()
        top.addWidget(left_w)
        top.addWidget(right_w)
        top.setStretchFactor(1, 1)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setTextVisible(False)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(120)

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.addWidget(top, 1)
        lay.addWidget(self.progress)
        lay.addWidget(self.log)
        # the whole page scrolls instead of forcing a window taller than the screen
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.NoFrame)
        page.setWidget(central)
        self.setCentralWidget(page)
        self.statusBar().showMessage("Ready.")

        menu = self.menuBar().addMenu("&Scanner")
        self.scanner_actions = [
            menu.addAction("Upload firmware from file…", self._firmware_file),
            menu.addAction("Upload firmware from Minolta software folder…", self._firmware_dir),
            menu.addAction("Calibrate…", self._calibrate),
            menu.addAction("Read raw calibration data (diagnostic)…", self._calibrate_raw)]
        menu.addSeparator()
        quit_action = menu.addAction("&Quit", self.close)
        quit_action.setShortcut(QKeySequence.Quit)          # Ctrl+Q
        self.quit_action = quit_action
        self.menuBar().addMenu("&Help").addAction("Quick guide", self._show_guide)

        self.worker = Worker()
        self.worker.log.connect(self._append)
        self.worker.frame_ready.connect(self._live_thumb)
        self.worker.failed.connect(self._error)
        self.worker.finished.connect(self._finish)
        self._done: Callable[[], None] = lambda: None
        self._single: int | None = None

    # -- helpers ---------------------------------------------------------
    def _append(self, msg: str) -> None:
        self.log.appendPlainText(msg)
        self.statusBar().showMessage(msg)

    def _error(self, msg: str) -> None:
        self._append(f"error: {msg}")
        self._set_busy(False)
        QMessageBox.critical(self, "filmscan", msg)

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Output folder", self.outdir.text())
        if d:
            self.outdir.setText(d)

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        for w in (self.btn_calibrate, self.btn_refresh, self.btn_scan, self.btn_load):
            w.setEnabled(not busy)
        for a in self.scanner_actions:
            a.setEnabled(not busy)
        self.btn_refresh.setEnabled(not busy)
        self.btn_cancel.setEnabled(busy)
        self.btn_save.setEnabled(not busy and bool(self.session.inputs))
        for b in self.rot_btns:
            b.setEnabled(not busy and self.thumbs.currentRow() >= 0)
        self._set_adjust_enabled()
        self.progress.setRange(0, 0 if busy else 1)

    def _run(self, work: Callable[[], None], done: Callable[[], None]) -> None:
        self._set_busy(True)
        self.cancel.clear()
        self._done = done
        self.worker.start(work)

    def _finish(self) -> None:
        self._set_busy(False)
        self._done()

    def _extra_args(self) -> list[str]:
        single = self._single
        return scan_args(self.film.currentText(),
                         f"{single}-{single}" if single else self.frames.text(),
                         self.quality.value(), self.prefix.text(), self.start.text(),
                         self.overwrite.isChecked(), self.keep_raw.isChecked(),
                         self.tiff16.isChecked(), self.autofocus.isChecked(),
                         self.autofocus_each.isChecked(), self.rotate_check.isChecked(),
                         self.dust_spin.value(),
                         self.pnm_files, self.flip_check.isChecked(),
                         self.sixteen.isChecked(), self.focus.text(), self.resolution.text(),
                         bool(single) and self.replace_check.isChecked(),
                         self.soft_init.isChecked())

    # -- actions ---------------------------------------------------------
    def _scan(self) -> None:
        self._single = self.single_spin.value() if self.mode_single.isChecked() else None
        self.pnm_files = []
        if self.calib_check.isChecked() and not self.calibrated:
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
        box = QMessageBox(QMessageBox.Question, CAL_REMOVE_TITLE, CAL_OFFER_TEXT, parent=self)
        yes = box.addButton("Calibrate now", QMessageBox.AcceptRole)
        no = box.addButton("Scan without calibrating", QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        return "calibrate" if box.clickedButton() is yes else "scan" if box.clickedButton() is no else "cancel"

    def _load(self) -> None:
        self._single = None
        files, _ = QFileDialog.getOpenFileNames(
            self, "Raw scanner PNM files (frame order)", "",
            "PNM (*.pnm *.ppm);;All files (*)")
        if files:
            self.pnm_files = list(files)
            self._acquire()

    def _acquire(self) -> None:
        self._stop_keepalive()
        self.cal_status.setText("")
        extra = self._extra_args()
        self._single = None
        out = Path(self.outdir.text()).expanduser()
        sig = self.worker.log

        self.thumbs.clear()
        self.pixmaps = {}
        self.preview.set_pixmap(None)

        def work() -> None:
            self.session.acquire(extra, sig.emit, self.cancel.is_set, out,
                                 on_preview=self.worker.frame_ready.emit)
            sig.emit("developing preview…")
            self.session.preview(sig.emit)

        self._run(work, self._show_thumbs)

    def _redevelop(self) -> None:
        extra = self._extra_args()
        sig = self.worker.log

        def work() -> None:
            self.session.set_options(extra)
            self.session.preview(sig.emit)

        self._run(work, self._show_thumbs)

    def _live_thumb(self, n: int) -> None:
        """Show a frame as soon as it is scanned (quick preview; the final
        strip-consistent preview replaces it when the run is over)."""
        pix = QPixmap(str(self.session.previews[n]))
        self.pixmaps[n] = pix
        icon = QIcon(pix.scaled(THUMB, THUMB, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        for row in range(self.thumbs.count()):
            item = self.thumbs.item(row)
            if item.data(Qt.UserRole) == n:
                item.setIcon(icon)
                break
        else:
            item = QListWidgetItem(icon, f"Frame {n}")
            item.setData(Qt.UserRole, n)
            item.setTextAlignment(Qt.AlignHCenter)
            self.thumbs.addItem(item)
        if self.thumbs.currentRow() < 0:
            self.thumbs.setCurrentRow(0)
        self._append(f"frame {n} is ready to inspect (quick preview)")

    def _show_thumbs(self) -> None:
        keep = max(self.thumbs.currentRow(), 0)
        self.thumbs.blockSignals(True)
        self.thumbs.clear()
        self.pixmaps = {}
        for n, path in self.session.previews.items():
            pix = QPixmap(str(path))
            self.pixmaps[n] = pix
            item = QListWidgetItem(QIcon(pix.scaled(
                THUMB, THUMB, Qt.KeepAspectRatio, Qt.SmoothTransformation)),
                f"Frame {n}")
            item.setData(Qt.UserRole, n)
            item.setTextAlignment(Qt.AlignHCenter)
            self.thumbs.addItem(item)
        self.thumbs.blockSignals(False)
        if self.thumbs.count():
            self.thumbs.setCurrentRow(min(keep, self.thumbs.count() - 1))
        self._append(f"{len(self.pixmaps)} frame(s) ready. Raw scans are already in "
                     f"{Path(self.outdir.text()) / 'raw'}; rotate/flip if needed, then press Save JPEGs. "
                     "Next film: take the holder out, insert the next one, press Scan strip "
                     "(the scanner is woken with a plain open first).")
        self._set_busy(False)
        if self.session.problems:
            msg = "\n\n".join(self.session.problems)
            self.session.problems = []
            self._append("error: " + msg)
            self._after_failed_strip()
            QMessageBox.critical(self, "filmscan: scan problem", msg)

    def _after_failed_strip(self) -> None:
        """The unit usually needs a power cycle: prepare the rescan of the missing frames."""
        left = self.session.unscanned
        if left:
            self.frames.setText(_cli.format_frames(left))
            self.calibrated = False     # calibrate again after the restart
            self.cal_status.setText("")
            self._append(f"Frames field set to the missing frames ({self.frames.text()}); "
                         "restart the scanner, then press Scan strip again.")

    def _current_frame(self) -> int | None:
        item = self.thumbs.currentItem()
        return item.data(Qt.UserRole) if item else None

    def _select(self, _row: int) -> None:
        n = self._current_frame()
        self.preview.set_pixmap(self.pixmaps.get(n) if n is not None else None)
        self.frame_label.setText(f"Frame {n}" if n is not None else "")
        for b in self.rot_btns:
            b.setEnabled(not self.busy and n is not None)
        self._load_adjust(n)
        self._set_adjust_enabled()

    # -- manual adjustments ------------------------------------------------
    def _set_adjust_enabled(self) -> None:
        on = not self.busy and self._current_frame() is not None
        for w in (*self.adj_sliders.values(), self.btn_adj_reset, self.btn_adj_all):
            w.setEnabled(on)

    def _adjust_from_sliders(self) -> Adjust:
        v = {k: s.value() / self.adj_scale[k] for k, s in self.adj_sliders.items()}
        head, dust = v.pop("headroom"), v.pop("dust")
        sl = self.adj_sliders
        return Adjust(headroom=None if sl["headroom"].value() == self.adj_default["headroom"]
                      else head,
                      dust=None if sl["dust"].value() == self.adj_default["dust"] else dust, **v)

    def _load_adjust(self, n: int | None) -> None:
        a = self.session.get_adjust(n) if n is not None else Adjust()
        vals = {"exposure": a.exposure, "brightness": a.brightness, "contrast": a.contrast,
                "warmth": a.warmth, "tint": a.tint,
                "headroom": a.headroom if a.headroom is not None
                else self.adj_default["headroom"] / self.adj_scale["headroom"],
                "dust": a.dust if a.dust is not None else self.adj_default["dust"] / 100,
                "crop_l": a.crop_l, "crop_r": a.crop_r, "crop_t": a.crop_t, "crop_b": a.crop_b}
        for k, s in self.adj_sliders.items():
            s.blockSignals(True)
            s.setValue(round(vals[k] * self.adj_scale[k]))
            s.blockSignals(False)
            self.adj_values[k].setText(f"{s.value() / self.adj_scale[k]:.2f}")

    def _adjust_changed(self) -> None:
        n = self._current_frame()
        if self.busy or n is None:
            return
        for k, s in self.adj_sliders.items():
            self.adj_values[k].setText(f"{s.value() / self.adj_scale[k]:.2f}")
        self.session.set_adjust(n, self._adjust_from_sliders())
        self._adj_timer.start()

    def _dust_default_changed(self, value: float) -> None:
        n = self._current_frame()
        sl = self.adj_sliders["dust"]
        follows = self.session.get_adjust(n).dust is None if n is not None else True
        self.adj_default["dust"] = round(value * 100)
        if follows:                      # a frame without its own value follows the setting
            sl.blockSignals(True)
            sl.setValue(self.adj_default["dust"])
            sl.blockSignals(False)
            self.adj_values["dust"].setText(f"{value:.2f}")
            if n is not None and not self.busy:
                self._adj_timer.start()

    def _open_viewer(self) -> None:
        n = self._current_frame()
        if self.busy or n is None:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.session.set_options(self._extra_args())
            path = self.session.render_full(n)
            pix = QPixmap(str(path))
        except Exception as exc:    # e.g. the raw scan is gone: a message, never a traceback
            self._append(f"error: {exc}")
            QMessageBox.warning(self, "filmscan", str(exc))
            return
        finally:
            QApplication.restoreOverrideCursor()
        self.viewer = ImageViewer(self, pix, f"Frame {n} (click: fit / 100 %, wheel: zoom, Esc: close)")
        self.viewer.exec()

    def _adjust_live(self) -> None:
        n = self._current_frame()
        if self.busy or n is None:
            return
        self.session.set_options(self._extra_args())
        try:
            arr = self.session.adjusted_preview(n)
        except Exception as exc:    # raw gone: say so, do not raise inside a slider callback
            self._append(f"error: {exc}")
            return
        h, w, _ = arr.shape
        img = QImage(arr.data, w, h, 3 * w, QImage.Format_RGB888).copy()
        pix = QPixmap.fromImage(img)
        self.pixmaps[n] = pix
        self.preview.set_pixmap(pix)
        item = self.thumbs.currentItem()
        if item is not None:
            item.setIcon(QIcon(pix.scaled(THUMB, THUMB, Qt.KeepAspectRatio,
                                          Qt.SmoothTransformation)))

    def _adjust_reset(self) -> None:
        n = self._current_frame()
        if n is None or self.busy:
            return
        self.session.set_adjust(n, Adjust())
        self._load_adjust(n)
        self._adjust_live()

    def _adjust_all(self) -> None:
        n = self._current_frame()
        if n is None or self.busy:
            return
        a = self.session.get_adjust(n)
        for m, _ in self.session.inputs:
            self.session.set_adjust(m, a)
        self._append("adjustments applied to all frames; Save JPEGs writes them")
        self._redevelop()

    def _rotate_selected(self, degrees: int) -> None:
        n = self._current_frame()
        if self.busy or n is None:
            return
        self.session.rotate(n, degrees)
        self._redevelop()

    def _flip_selected(self) -> None:
        n = self._current_frame()
        if self.busy or n is None:
            return
        self.session.flip(n)
        self._redevelop()

    def _save(self) -> None:
        out = Path(self.outdir.text()).expanduser()
        extra = self._extra_args()
        name = self.prefix.text()
        sig = self.worker.log

        def work() -> None:
            self.session.set_options(extra)
            files = self.session.save(out, name, sig.emit)
            sig.emit(f"saved {len(files)} JPEG(s) to {out}")

        self._run(work, lambda: None)

    # -- scanner maintenance (filmscan.device) ---------------------------
    def _firmware_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "DS_Dual3.BIN or a vendor file containing it", "", "All files (*)")
        if path:
            self._upload_firmware(path)

    def _firmware_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Folder of the Minolta software (searched for DS_Dual3.BIN)")
        if path:
            self._upload_firmware(path)

    def _upload_firmware(self, path: str) -> None:
        self._stop_keepalive()
        sig = self.worker.log
        self._run(lambda: device.upload_firmware(Path(path), sig.emit, cancelled=self.cancel.is_set),
                  lambda: self._append("firmware upload finished."))

    def _show_guide(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(GUIDE_TITLE)
        text = QPlainTextEdit(GUIDE)
        text.setReadOnly(True)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dlg.reject)
        lay = QVBoxLayout(dlg)
        lay.addWidget(text)
        lay.addWidget(buttons)
        dlg.resize(640, 560)
        dlg.exec()

    def _ask_remove_holder(self) -> str:
        """'go', 'skip' or 'cancel'."""
        box = QMessageBox(QMessageBox.Question, CAL_REMOVE_TITLE, CAL_REMOVE_TEXT, parent=self)
        go = box.addButton("Calibrate", QMessageBox.AcceptRole)
        skip = box.addButton("Skip calibration", QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        return "go" if box.clickedButton() is go else "skip" if box.clickedButton() is skip else "cancel"

    def _tell_insert_holder(self) -> None:
        box = QMessageBox(QMessageBox.Information, CAL_REMOVE_TITLE, CAL_INSERT_TEXT, parent=self)
        box.addButton(CAL_INSERT_BUTTON, QMessageBox.AcceptRole)
        box.exec()

    def _calibrate(self) -> None:
        self._calibration_flow(self._ready_hint)

    def _calibrate_raw(self) -> None:
        """Diagnostic: the libusb helper that reads and prints the raw data."""
        self._calibration_flow(self._ready_hint, raw=True)

    def _calibration_flow(self, then: Callable[[], None], raw: bool = False,
                          ask_insert: bool = False) -> None:
        self._stop_keepalive()
        """Ask to remove the holder, read the calibration data, ask to insert
        the holder again; then call `then`. Cancel stops everything, skip
        goes on without calibrating."""
        ans = self._ask_remove_holder()
        if ans == "cancel":
            return
        if ans == "skip":
            self.calibrated = True
            self._calibrated_at = None
            self._append("calibration skipped")
            then()
            return
        sig = self.worker.log

        def done() -> None:
            self.calibrated = True
            self._append("calibration data read.")
            if ask_insert:      # started from Scan: the holder has to go in before it can scan
                self._tell_insert_holder()
            self._calibrated_at = time.monotonic()
            then()

        if raw:
            work = lambda: device.read_calibration(sig.emit, cancelled=self.cancel.is_set)  # noqa: E731
        else:
            work = lambda: run_backend_calibration(sig.emit, self.cancel.is_set)  # noqa: E731
        self._run(work, done)

    def _refresh_device(self, then: Callable[[], None] = lambda: None) -> None:
        self._stop_keepalive()
        self.scanner_label.setText("looking for the scanner …")
        result: list[str] = []

        def done() -> None:
            self.scanner_label.setText(result[0])
            self._append(f"scanner: {result[0]}")
            then()

        self._run(lambda: result.append(find_scanner()), done)

    # -- keep the scanner awake while filmscan idles (it sleeps after ~40 s) ---
    def _start_keepalive(self) -> None:
        self._stop_keepalive()
        self.keepalive = make_keepalive(self.worker.log.emit)
        self.keepalive.start()

    def _stop_keepalive(self) -> None:
        ka = getattr(self, "keepalive", None)
        if ka is not None:
            ka.stop()
            self.keepalive = None

    def _verify_holder(self, then: Callable[[], None]) -> None:
        """After the user confirmed the holder: look whether the unit really sees it (a scan
        without a holder hangs it). Only then keep-alive pings (a ping with the holder in is a
        short open; with the holder out it would run a 10 s calibration) and the settle time."""
        sig = self.worker.log
        state: list = []

        def work() -> None:
            sig.emit("checking that the film holder is detected …")
            state.append(check_holder(sig.emit, self.cancel.is_set))

        def done() -> None:
            if state and state[0] is False:
                self._append("no film holder detected")
                if self._ask_no_holder():
                    self._verify_holder(then)
                return
            self._append("film holder detected" if state and state[0] else
                         "holder check: unknown, continuing")
            self._settle_remaining(then)

        self._run(work, done)

    def _ask_no_holder(self) -> bool:
        """True: try again; False: give up."""
        box = QMessageBox(QMessageBox.Warning, CAL_REMOVE_TITLE, CAL_NOHOLDER_TEXT, parent=self)
        retry = box.addButton("Check again", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        return box.clickedButton() is retry

    def _ready_hint(self) -> None:
        """No dialog: a status line, the window stays usable for the settings."""
        msg = "Calibrated. Insert the holder, then press Scan."
        self.cal_status.setText(msg)
        self._append(msg)
        self._tell_ready()

    def _tell_ready(self) -> None:
        QMessageBox.information(self, CAL_REMOVE_TITLE, CAL_READY_TEXT)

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
        sig = self.worker.log
        secs = SETTLE_SECONDS if seconds is None else seconds

        def work() -> None:
            sig.emit(f"waiting {secs:.0f} s for the unit to settle")
            _cli.sleep_cancellable(secs, self.cancel.is_set)

        self._run(work, then)

    def startup_check(self) -> None:
        """Called once after the window is shown."""
        def hint() -> None:
            if not self.calibrated and not self.busy:
                self._append("The scanner is not calibrated yet. Change the settings, then press "
                             "Scan (it offers to calibrate) or press 'Calibrate scanner' first.")

        self._refresh_device(hint)

    def closeEvent(self, ev) -> None:  # noqa: N802
        self._remember_size()
        self._stop_keepalive()
        stop_worker(self.worker.thread, self.cancel, self._append)
        self.session.close()
        super().closeEvent(ev)


def install_sigint(app: QApplication) -> QTimer:
    """Ctrl+C in the terminal closes the GUI (Qt's event loop would swallow SIGINT): a handler
    plus a timer that lets the Python interpreter run now and then. Closing stops a running
    scanimage gently."""
    import signal

    def handler(*_a) -> None:
        app.closeAllWindows()
        app.quit()

    signal.signal(signal.SIGINT, handler)
    tick = QTimer(app)
    tick.timeout.connect(lambda: None)
    tick.start(200)
    return tick


def main(argv: list[str] | None = None) -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    win = MainWindow()
    win.show()
    QTimer.singleShot(300, win.startup_check)
    install_sigint(app)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
