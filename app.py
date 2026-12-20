"""PhotoSort - the window people use."""
from __future__ import annotations

import datetime
import os
import shutil
import sys
import tempfile
import threading
import time

import numpy as np
from PySide6.QtCore import QObject, QSettings, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QFrame, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QMainWindow, QMessageBox, QProgressBar, QProgressDialog, QPushButton,
                               QSlider, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from . import ai, grading, imageio, straighten, updater, usb
from .pipeline import Session, Settings
from .version import APP_NAME, VERSION
from .views import EditCanvas, PhotoView

G, Y, R = grading.GREEN, grading.YELLOW, grading.RED
COLORS = {G: "#27c46b", Y: "#f5c518", R: "#e5484d", "": "#555"}
NAMES = {G: "KEEP", Y: "NOT SURE", R: "TRASH", "": "..."}

STYLE = """
QWidget { background: #17181b; color: #eee; font-size: 15px; }
QPushButton { background: #2c2f36; border: 1px solid #444; border-radius: 8px; padding: 10px 18px; }
QPushButton:hover { background: #3a3e47; }
QPushButton:disabled { color: #777; background: #222; }
QPushButton#primary { background: #2f6fed; border: none; font-weight: bold; }
QPushButton#primary:hover { background: #4682ff; }
QPushButton#primary:disabled { background: #2a3550; color: #8a93a8; }
QLineEdit, QComboBox { background: #23252a; border: 1px solid #444; border-radius: 6px; padding: 7px; }
QGroupBox { border: 1px solid #333; border-radius: 10px; margin-top: 14px; padding: 14px; font-weight: bold; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; }
QCheckBox { spacing: 10px; }
QCheckBox::indicator { width: 22px; height: 22px; border: 2px solid #888; border-radius: 5px; background: #23252a; }
QCheckBox::indicator:checked { background: #2f6fed; border-color: #2f6fed; image: none; }
QTableWidget { background: #1d1f23; gridline-color: #2c2f36; border: 1px solid #333; border-radius: 8px; }
QTableWidget::item { padding: 8px; }
QTableWidget::item:selected { background: #2f6fed; }
QHeaderView::section { background: #23252a; color: #bbb; padding: 8px; border: none; }
QPushButton:checked { background: #2f6fed; border-color: #2f6fed; }
QSlider::groove:horizontal { height: 6px; background: #444; border-radius: 3px; }
QSlider::handle:horizontal { background: #2f6fed; width: 20px; margin: -8px 0; border-radius: 10px; }
QProgressBar { border: 1px solid #444; border-radius: 8px; text-align: center; height: 28px; }
QProgressBar::chunk { background: #2f6fed; border-radius: 8px; }
"""


def big_label(text, size=15, bold=False):
    l = QLabel(text)
    l.setStyleSheet(f"font-size:{int(size * 1.4)}px;" + ("font-weight:bold;" if bold else ""))
    l.setWordWrap(True)
    return l


def button(text, slot=None, primary=False, checkable=False):
    b = QPushButton(text)
    if primary:
        b.setObjectName("primary")
    b.setCheckable(checkable)
    b.setFocusPolicy(Qt.NoFocus)
    if slot:
        b.clicked.connect(slot)
    return b


def open_in_explorer(path: str):
    os.makedirs(path, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(path)  # noqa
    else:
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))


# --------------------------------------------------------------------------- job list storage
def job_dirs(qs: QSettings) -> list[str]:
    v = qs.value("jobs", [])
    if isinstance(v, str):
        v = [v]
    return [d for d in (v or []) if os.path.exists(os.path.join(d, "session.json"))]


def remember_job(qs: QSettings, work_dir: str):
    d = [x for x in job_dirs(qs) if os.path.normcase(x) != os.path.normcase(work_dir)]
    qs.setValue("jobs", [work_dir] + d)


def forget_job(qs: QSettings, work_dir: str):
    qs.setValue("jobs", [x for x in job_dirs(qs) if os.path.normcase(x) != os.path.normcase(work_dir)])


# --------------------------------------------------------------------------- background work
class ProcessWorker(QThread):
    progress = Signal(int, int)
    done = Signal(bool)

    def __init__(self, session: Session, todo: list):
        super().__init__()
        self.session, self.todo = session, todo
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def run(self):
        total = len(self.todo)
        for n, item in enumerate(self.todo, 1):
            if self._stop.is_set():
                self.session.save()
                self.done.emit(False)
                return
            self.session.process(item)
            self.progress.emit(n, total)
            if n % 20 == 0:
                self.session.save()
        self.session.save()
        self.done.emit(True)


class ExportWorker(QThread):
    progress = Signal(int, int, str)
    done = Signal(str)  # "" = ok, else error

    def __init__(self, session: Session, items: list, dest: str):
        super().__init__()
        self.session, self.items, self.dest = session, items, dest
        self.cancelled = False

    def run(self):
        try:
            total = len(self.items)
            for n, item in enumerate(self.items, 1):
                if self.cancelled:
                    self.done.emit("cancelled")
                    return
                if not item.out or not os.path.exists(item.out):
                    self.progress.emit(n - 1, total, f"Editing {os.path.basename(item.src)}...")
                    self.session.process(item, force_edit=True)
                src = self.session.display_path(item)
                dst = os.path.join(self.dest, item.rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
                self.progress.emit(n, total, os.path.basename(src))
            self.session.save()
            self.done.emit("")
        except Exception as e:
            self.done.emit(str(e))


class FuncWorker(QThread):
    """Run one function in the background (so the window never freezes)."""
    result = Signal(object)

    def __init__(self, fn, *args):
        super().__init__()
        self.fn, self.args = fn, args

    def run(self):
        try:
            self.result.emit(self.fn(*self.args))
        except Exception as e:
            self.result.emit(e)


class UpdateChecker(QObject):
    found = Signal(str, str)
    none = Signal(str)

    def start(self):
        def go():
            try:
                r = updater.check()
                if r:
                    self.found.emit(*r)
                else:
                    self.none.emit("")
            except Exception as e:
                self.none.emit(str(e))
        threading.Thread(target=go, daemon=True).start()


# --------------------------------------------------------------------------- jobs page
class JobsPage(QWidget):
    new_job = Signal()
    open_job = Signal(str)
    usb_job = Signal(str)
    check_updates = Signal()

    def __init__(self, qs: QSettings):
        super().__init__()
        self.qs = qs
        self.dirs: list[str] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(40, 30, 40, 30)
        top = QHBoxLayout()
        top.addWidget(big_label(f"{APP_NAME} - Jobs", 24, True), 1)
        top.addWidget(button("Check for updates", self.check_updates.emit))
        top.addWidget(button("+  New job", self.new_job.emit, primary=True))
        lay.addLayout(top)
        lay.addWidget(big_label("Every folder of photos you work on is a job. Double-click a job to open it.", 12))

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Job", "Photos", "Keep", "Not sure", "Trash", "Started", "Status"])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(6, QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.cellDoubleClicked.connect(lambda r, c: self.open_job.emit(self.dirs[r]))
        lay.addWidget(self.table, 1)

        row = QHBoxLayout()
        row.addWidget(button("Open", lambda: self._sel(self.open_job.emit), primary=True))
        row.addWidget(button("Show files", lambda: self._sel(lambda d: open_in_explorer(os.path.join(d, "edited")))))
        row.addWidget(button("Save to USB", lambda: self._sel(self.usb_job.emit)))
        row.addStretch(1)
        row.addWidget(button("Add a job folder...", self.add_existing))
        row.addWidget(button("Remove from list", lambda: self._sel(self.remove)))
        lay.addLayout(row)
        self.empty = big_label("No jobs yet. Click  + New job  to start.", 14)
        self.empty.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.empty)

    def _sel(self, fn):
        r = self.table.currentRow()
        if 0 <= r < len(self.dirs):
            fn(self.dirs[r])
        else:
            QMessageBox.information(self, APP_NAME, "Click a job in the list first.")

    def refresh(self):
        self.dirs = job_dirs(self.qs)
        self.table.setRowCount(0)
        for d in self.dirs:
            try:
                s = Session.load(d)
            except Exception:
                continue
            c = s.counts()
            if c[""]:
                status = f"Not finished ({c['']} photos left) - open to continue"
            elif c[Y]:
                status = f"{c[Y]} photo{'s' if c[Y] != 1 else ''} to decide"
            elif s.exported:
                status = "Saved: " + s.exported
            else:
                status = "Ready to save"
            vals = [s.name, len(s.items), c[G], c[Y], c[R],
                    datetime.datetime.fromtimestamp(s.created).strftime("%b %d, %Y  %I:%M %p"), status]
            r = self.table.rowCount()
            self.table.insertRow(r)
            for i, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if i in (2, 3, 4) and v:
                    it.setForeground({2: Qt.green, 3: Qt.yellow, 4: Qt.red}[i])
                if i in (1, 2, 3, 4):
                    it.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(r, i, it)
            self.table.setRowHeight(r, 44)
        self.dirs = self.dirs[:self.table.rowCount()]
        self.empty.setVisible(not self.dirs)
        if self.dirs:
            self.table.selectRow(0)

    def add_existing(self):
        d = QFileDialog.getExistingDirectory(self, "Choose a '... - PhotoSort' job folder", self.qs.value("last_dir", ""))
        if not d:
            return
        if not os.path.exists(os.path.join(d, "session.json")):
            QMessageBox.warning(self, APP_NAME, "That folder isn't a PhotoSort job.\n"
                                "Pick a folder whose name ends in ' - PhotoSort'.")
            return
        remember_job(self.qs, d)
        self.refresh()

    def remove(self, d):
        r = QMessageBox.question(self, APP_NAME, "Remove this job from the list?\n\n"
                                 "Yes = just hide it from the list (files stay on the computer)\n"
                                 "No = keep it", QMessageBox.Yes | QMessageBox.No)
        if r == QMessageBox.Yes:
            forget_job(self.qs, d)
            self.refresh()


# --------------------------------------------------------------------------- new job page
class NewJobPage(QWidget):
    start = Signal(str, object)
    back = Signal()

    def __init__(self, settings: QSettings):
        super().__init__()
        self.qs = settings
        self.folder = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(120, 30, 120, 40)
        lay.addWidget(button("<  All jobs", self.back.emit), 0, Qt.AlignLeft)
        lay.addWidget(big_label("New job", 26, True))
        lay.addWidget(big_label("Pick a folder of photos. They get turned upright, straightened, cleaned up and "
                                "sorted into Keep / Not sure / Trash. Your original photos are never changed.", 13))

        row = QHBoxLayout()
        pick = button("Choose photo folder...", self.choose, primary=True)
        self.folder_lbl = big_label("No folder chosen", 13)
        row.addWidget(pick)
        row.addWidget(self.folder_lbl, 1)
        lay.addLayout(row)

        box = QGroupBox("What to do")
        form = QVBoxLayout(box)
        self.chk_rotate = QCheckBox("Turn sideways / upside-down photos the right way up")
        self.chk_rotate.setChecked(self.qs.value("auto_rotate", True, bool))
        form.addWidget(self.chk_rotate)
        self.chk_straight = QCheckBox("Straighten crooked photos")
        self.chk_straight.setChecked(self.qs.value("straighten", True, bool))
        form.addWidget(self.chk_straight)
        self.chk_remove = QCheckBox("Remove things from the background:")
        self.chk_remove.setChecked(self.qs.value("remove", False, bool))
        self.targets = QLineEdit(self.qs.value("targets", "umbrella"))
        self.targets.setPlaceholderText("e.g. umbrella, person, car, chair, bottle")
        self.targets.textChanged.connect(self.check_targets)
        self.target_hint = big_label("", 11)
        r2 = QHBoxLayout()
        r2.addWidget(self.chk_remove)
        r2.addWidget(self.targets, 1)
        form.addLayout(r2)
        form.addWidget(self.target_hint)
        form.addWidget(big_label("Tip: for light reflections or anything else, open a photo and use the Magic "
                                 "Eraser in Edit.", 11))
        r3 = QHBoxLayout()
        r3.addWidget(QLabel("How picky the sorting is:"))
        self.strict = QComboBox()
        self.strict.addItems(["1 - Very relaxed", "2 - Relaxed", "3 - Normal", "4 - Strict", "5 - Very strict"])
        self.strict.setCurrentIndex(int(self.qs.value("strictness", 3)) - 1)
        r3.addWidget(self.strict)
        r3.addStretch(1)
        form.addLayout(r3)
        lay.addWidget(box)

        self.go = button("Start", self.on_start, primary=True)
        self.go.setMinimumHeight(54)
        self.go.setEnabled(False)
        lay.addWidget(self.go)
        lay.addStretch(1)
        self.check_targets()

    def reset(self):
        self.folder = ""
        self.folder_lbl.setText("No folder chosen")
        self.go.setEnabled(False)

    def check_targets(self):
        found, unknown = ai.parse_targets(self.targets.text())
        msg = ("Will remove: " + ", ".join(found)) if found else "Type what to remove."
        if unknown:
            msg += "   |   Not recognized: " + ", ".join(unknown)
        self.target_hint.setText(msg)

    def choose(self):
        d = QFileDialog.getExistingDirectory(self, "Choose the folder with the photos", self.qs.value("last_dir", ""))
        if not d:
            return
        self.folder = d
        self.qs.setValue("last_dir", d)
        n = len(imageio.list_images(d))
        self.folder_lbl.setText(f"{d}\n{n} photos found")
        self.go.setEnabled(n > 0)

    def on_start(self):
        found, _ = ai.parse_targets(self.targets.text())
        st = Settings(straighten=self.chk_straight.isChecked(), auto_rotate=self.chk_rotate.isChecked(),
                      remove=self.chk_remove.isChecked() and bool(found),
                      remove_targets=found, strictness=self.strict.currentIndex() + 1)
        for k, v in [("straighten", st.straighten), ("auto_rotate", st.auto_rotate),
                     ("remove", self.chk_remove.isChecked()), ("targets", self.targets.text()),
                     ("strictness", st.strictness)]:
            self.qs.setValue(k, v)
        self.start.emit(self.folder, st)


class ProgressPage(QWidget):
    stop = Signal()

    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(80, 80, 80, 80)
        lay.addStretch(1)
        self.title = big_label("Working on your photos...", 22, True)
        self.bar = QProgressBar()
        self.info = big_label("", 14)
        self.device = big_label("", 11)
        b = button("Stop (you can continue later from the job list)", self.stop.emit)
        for w in (self.title, self.bar, self.info, self.device, b):
            lay.addWidget(w)
        lay.addStretch(2)
        self.t0 = time.time()

    def begin(self, total):
        self.t0 = time.time()
        self.bar.setMaximum(max(1, total))
        self.bar.setValue(0)
        self.info.setText(f"0 of {total}")

    def update(self, n, total):
        self.bar.setValue(n)
        el = time.time() - self.t0
        eta = el / n * (total - n) if n else 0
        m, s = divmod(int(eta), 60)
        h, m = divmod(m, 60)
        left = f"{h}h {m}m" if h else (f"{m}m {s}s" if m else f"{s}s")
        self.info.setText(f"{n} of {total}  -  about {left} left")
        self.device.setText(f"Using: {ai.device_name}")


# --------------------------------------------------------------------------- review page
class ReviewPage(QWidget):
    export_usb = Signal()
    export_folder = Signal()
    to_jobs = Signal()
    edit = Signal(object)

    def __init__(self):
        super().__init__()
        self.session: Session | None = None
        self.view: list[int] = []
        self.pos = 0
        self.show_original = False
        self.setFocusPolicy(Qt.StrongFocus)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        top = QHBoxLayout()
        top.addWidget(button("<  All jobs", self.to_jobs.emit))
        self.name = big_label("", 14, True)
        self.counts = QLabel()
        self.counts.setTextFormat(Qt.RichText)
        self.filter = QComboBox()
        self.filter.setFocusPolicy(Qt.NoFocus)
        self.filter.addItems(["All photos", "Not sure (yellow)", "Trash (red)", "Keep (green)"])
        self.filter.currentIndexChanged.connect(self.apply_filter)
        top.addWidget(self.name, 1)
        top.addWidget(self.counts)
        top.addSpacing(16)
        top.addWidget(QLabel("Show:"))
        top.addWidget(self.filter)
        lay.addLayout(top)

        mid = QHBoxLayout()
        self.left, self.right = QFrame(), QFrame()
        for b in (self.left, self.right):
            b.setFixedWidth(46)
        self.img = PhotoView()
        self.img.zoomed.connect(lambda z: self.zoom_lbl.setText("100% - drag to look around, double-click to fit"
                                                                if z else ""))
        mid.addWidget(self.left)
        mid.addWidget(self.img, 1)
        mid.addWidget(self.right)
        lay.addLayout(mid, 1)

        self.status = big_label("", 20, True)
        self.status.setAlignment(Qt.AlignCenter)
        self.reasons = big_label("", 13)
        self.reasons.setAlignment(Qt.AlignCenter)
        self.zoom_lbl = big_label("", 11)
        self.zoom_lbl.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.status)
        lay.addWidget(self.reasons)
        lay.addWidget(self.zoom_lbl)

        bottom = QHBoxLayout()
        hint = big_label("Arrows = next/back   ENTER = up (Trash > Not sure > Keep)   BACKSPACE = down   "
                         "hold SPACE = original   Z = zoom 100%   E = edit   Y = next 'not sure'", 11)
        self.btn_next_y = button("Next 'not sure'", self.next_yellow)
        self.btn_edit = button("Edit photo", lambda: self.current() and self.edit.emit(self.current()))
        self.btn_files = button("Show files", lambda: self.session and open_in_explorer(
            os.path.join(self.session.work_dir, "edited")))
        self.btn_folder = button("Save to folder...", self.export_folder.emit)
        self.btn_usb = button("Save to USB", self.export_usb.emit, primary=True)
        bottom.addWidget(hint, 1)
        for b in (self.btn_next_y, self.btn_edit, self.btn_files, self.btn_folder, self.btn_usb):
            bottom.addWidget(b)
        lay.addLayout(bottom)

    def load(self, session: Session):
        self.session = session
        self.filter.blockSignals(True)
        self.filter.setCurrentIndex(0)
        self.filter.blockSignals(False)
        self.apply_filter()
        self.setFocus()

    def apply_filter(self):
        want = {0: None, 1: Y, 2: R, 3: G}[self.filter.currentIndex()]
        items = self.session.items
        self.view = [i for i, it in enumerate(items) if it.status and (want is None or it.status == want)]
        self.pos = 0
        self.refresh()
        self.setFocus()

    def current(self):
        if not self.view or not self.session:
            return None
        return self.session.items[self.view[self.pos]]

    def refresh(self, reload_image=True):
        c = self.session.counts()
        self.counts.setText(
            f"<span style='color:{COLORS[G]};font-size:17px'>&#9679; {c[G]} keep</span>&nbsp;&nbsp;"
            f"<span style='color:{COLORS[Y]};font-size:17px'>&#9679; {c[Y]} not sure</span>&nbsp;&nbsp;"
            f"<span style='color:{COLORS[R]};font-size:17px'>&#9679; {c[R]} trash</span>")
        tip = f"Decide the {c[Y]} 'not sure' photos first" if c[Y] else ""
        self.btn_usb.setToolTip(tip)
        self.btn_folder.setToolTip(tip)
        self.btn_next_y.setEnabled(c[Y] > 0)
        self.btn_next_y.setText(f"Next 'not sure' ({c[Y]} left)" if c[Y] else "All decided")

        it = self.current()
        if not it:
            self.name.setText("No photos in this view")
            self.img.scene().clearSelection()
            self.status.setText("")
            self.reasons.setText("")
            for b in (self.left, self.right):
                b.setStyleSheet("background:#333;border-radius:8px;")
            return
        col = COLORS[it.status]
        for b in (self.left, self.right):
            b.setStyleSheet(f"background:{col};border-radius:8px;")
        self.name.setText(f"{self.pos + 1} of {len(self.view)}   -   {it.rel}")
        self.status.setText(NAMES[it.status])
        self.status.setStyleSheet(f"color:{col};font-size:30px;font-weight:bold;")
        bits = list(it.reasons) + list(it.edits)
        if it.status != it.auto_status:
            bits.append(f"(you changed this - the app said {NAMES[it.auto_status].lower()})")
        if self.show_original:
            bits = ["ORIGINAL (before edits)"]
        self.reasons.setText("   |   ".join(bits))
        if reload_image:
            self.img.show_path(it.src if self.show_original else self.session.display_path(it))

    def move(self, d):
        if self.view:
            p = max(0, min(len(self.view) - 1, self.pos + d))
            if p != self.pos:
                self.pos = p
                self.refresh()

    def change(self, step):
        it = self.current()
        if not it:
            return
        i = grading.ORDER.index(it.status)
        j = max(0, min(2, i + step))
        if i != j:
            it.status = grading.ORDER[j]
            self.session.save()
            self.refresh(reload_image=False)

    def next_yellow(self):
        items = self.session.items
        if self.filter.currentIndex() not in (0, 1):
            self.filter.setCurrentIndex(0)
        n = len(self.view)
        for k in range(1, n + 1):
            p = (self.pos + k) % n
            if items[self.view[p]].status == Y:
                self.pos = p
                self.refresh()
                return

    def keyPressEvent(self, e):
        k = e.key()
        if k in (Qt.Key_Right, Qt.Key_Down, Qt.Key_PageDown):
            self.move(1)
        elif k in (Qt.Key_Left, Qt.Key_Up, Qt.Key_PageUp):
            self.move(-1)
        elif k in (Qt.Key_Return, Qt.Key_Enter):
            self.change(+1)
        elif k in (Qt.Key_Backspace, Qt.Key_Delete):
            self.change(-1)
        elif k == Qt.Key_Home:
            self.pos = 0
            self.refresh()
        elif k == Qt.Key_End:
            self.pos = max(0, len(self.view) - 1)
            self.refresh()
        elif k == Qt.Key_Y:
            self.next_yellow()
        elif k == Qt.Key_Z:
            self.img.toggle_zoom()
        elif k == Qt.Key_E and self.current():
            self.edit.emit(self.current())
        elif k == Qt.Key_Space and not e.isAutoRepeat():
            self.show_original = True
            self.refresh()
        else:
            super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        if e.key() == Qt.Key_Space and not e.isAutoRepeat():
            self.show_original = False
            self.refresh()
        else:
            super().keyReleaseEvent(e)


# --------------------------------------------------------------------------- editor page
class EditorPage(QWidget):
    closed = Signal(bool)  # True = saved

    def __init__(self):
        super().__init__()
        self.session = None
        self.item = None
        self.photo = None
        self.bgr = None
        self.undo: list[np.ndarray] = []
        self.dirty = False
        self.busy = False
        self.setFocusPolicy(Qt.StrongFocus)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        top = QHBoxLayout()
        top.addWidget(button("<  Back to photos", self.cancel))
        self.title = big_label("", 14, True)
        top.addWidget(self.title, 1)
        self.btn_undo = button("Undo", self.do_undo)
        top.addWidget(self.btn_undo)
        top.addWidget(button("Start over from original", self.start_over))
        top.addWidget(button("Save", self.save, primary=True))
        lay.addLayout(top)

        body = QHBoxLayout()
        tools = QVBoxLayout()
        self.t_move = button("Look / zoom", lambda: self.set_tool("move"), checkable=True)
        self.t_straight = button("Straighten", lambda: self.set_tool("straighten"), checkable=True)
        self.t_erase = button("Magic eraser", lambda: self.set_tool("erase"), checkable=True)
        for b in (self.t_move, self.t_straight, self.t_erase):
            b.setMinimumHeight(48)
            tools.addWidget(b)
        tools.addSpacing(16)
        tools.addWidget(button("Turn left", lambda: self.turn(1)))
        tools.addWidget(button("Turn right", lambda: self.turn(-1)))
        tools.addSpacing(16)

        # straighten panel
        self.p_straight = QGroupBox("Straighten")
        ps = QVBoxLayout(self.p_straight)
        self.angle_lbl = big_label("0.0 degrees", 13, True)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(-150, 150)
        self.slider.setFocusPolicy(Qt.NoFocus)
        self.slider.valueChanged.connect(self.angle_changed)
        ps.addWidget(self.angle_lbl)
        ps.addWidget(self.slider)
        nudge = QHBoxLayout()
        nudge.addWidget(button("-0.1", lambda: self.slider.setValue(self.slider.value() - 1)))
        nudge.addWidget(button("+0.1", lambda: self.slider.setValue(self.slider.value() + 1)))
        ps.addLayout(nudge)
        ps.addWidget(button("Auto", self.auto_straighten))
        ps.addWidget(button("Apply", self.apply_angle, primary=True))
        ps.addWidget(big_label("Line up the grid with a wall, floor or table edge. The dark edges get "
                               "trimmed off.  Keys: < and >", 10))
        tools.addWidget(self.p_straight)

        # eraser panel
        self.p_erase = QGroupBox("Magic eraser")
        pe = QVBoxLayout(self.p_erase)
        pe.addWidget(QLabel("Brush size"))
        self.brush = QSlider(Qt.Horizontal)
        self.brush.setRange(6, 200)
        self.brush.setValue(40)
        self.brush.setFocusPolicy(Qt.NoFocus)
        self.brush.valueChanged.connect(lambda v: setattr(self.canvas, "brush_screen", v))
        pe.addWidget(self.brush)
        pe.addWidget(big_label("Paint over the thing to remove (a reflection, a person, a cable...). "
                               "It disappears when you let go of the mouse. Cover it fully, edges too. "
                               "Zoom in with the mouse wheel for small things.  Keys: [ and ] change the size", 10))
        tools.addWidget(self.p_erase)
        tools.addStretch(1)
        side = QWidget()
        side.setLayout(tools)
        side.setFixedWidth(260)
        body.addWidget(side)

        self.canvas = EditCanvas()
        self.canvas.stroke_done.connect(self.erase_stroke)
        body.addWidget(self.canvas, 1)
        lay.addLayout(body, 1)
        self.busy_lbl = big_label("", 13, True)
        self.busy_lbl.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.busy_lbl)
        QShortcut(QKeySequence.Undo, self, self.do_undo)
        QShortcut(QKeySequence.Save, self, self.save)

    # ---- open / close
    def open(self, session, item):
        self.session, self.item = session, item
        self.photo = imageio.Photo(session.display_path(item))
        self.bgr = self.photo.bgr
        self.undo.clear()
        self.dirty = False
        self.title.setText(f"Editing: {item.rel}")
        self.canvas.set_bgr(self.bgr)
        self.set_tool("move")
        self._update_buttons()
        self.setFocus()

    def _update_buttons(self):
        self.btn_undo.setEnabled(bool(self.undo) and not self.busy)

    def _push(self, new_bgr):
        self.undo.append(self.bgr)
        del self.undo[:-6]  # keep the last 6 steps
        self.bgr = new_bgr
        self.dirty = True
        self.canvas.set_bgr(self.bgr)
        if self.canvas.mode != "move":
            self.canvas.set_mode(self.canvas.mode)
        self._update_buttons()

    def set_tool(self, mode):
        if self.canvas.mode == "straighten" and mode != "straighten" and self.slider.value():
            self.apply_angle()
        self.t_move.setChecked(mode == "move")
        self.t_straight.setChecked(mode == "straighten")
        self.t_erase.setChecked(mode == "erase")
        self.p_straight.setVisible(mode == "straighten")
        self.p_erase.setVisible(mode == "erase")
        self.canvas.set_mode(mode)
        self.canvas.brush_screen = self.brush.value()

    # ---- straighten
    def angle_changed(self, v):
        self.angle_lbl.setText(f"{v / 10:+.1f} degrees")
        self.canvas.set_angle(v / 10)

    def auto_straighten(self):
        tilt, _c = straighten.detect_tilt(self.bgr)
        if tilt is None:
            QMessageBox.information(self, APP_NAME, "Couldn't find straight lines to go by. Use the slider instead.")
            return
        self.slider.setValue(int(round(tilt * 10)))

    def apply_angle(self):
        v = self.slider.value() / 10
        if not v:
            return
        # canvas turns clockwise for positive v; rotate_and_crop(v) turns the photo the same way
        out, _a = straighten.rotate_and_crop(self.bgr, v)
        self.slider.blockSignals(True)
        self.slider.setValue(0)
        self.slider.blockSignals(False)
        self.angle_lbl.setText("0.0 degrees")
        self._push(out)

    def turn(self, k):
        if self.slider.value():
            self.apply_angle()
        self._push(np.ascontiguousarray(np.rot90(self.bgr, k)))

    # ---- eraser
    def erase_stroke(self, mask):
        if self.busy or not mask.any():
            self.canvas.clear_mask()
            return
        self.busy = True
        self.busy_lbl.setText("Erasing...")
        self.setCursor(Qt.WaitCursor)
        self._worker = FuncWorker(ai.erase, self.bgr, mask)
        self._worker.result.connect(self._erased)
        self._worker.start()

    def _erased(self, res):
        self.busy = False
        self.busy_lbl.setText("")
        self.unsetCursor()
        if isinstance(res, Exception):
            QMessageBox.warning(self, APP_NAME, f"Couldn't erase that:\n{res}")
            self.canvas.clear_mask()
            return
        t = self.canvas.transform()
        h_val = self.canvas.horizontalScrollBar().value()
        v_val = self.canvas.verticalScrollBar().value()
        fit = self.canvas.fit
        self._push(res)
        if not fit:  # stay zoomed where you were
            self.canvas.fit = False
            self.canvas.setTransform(t)
            self.canvas.horizontalScrollBar().setValue(h_val)
            self.canvas.verticalScrollBar().setValue(v_val)

    # ---- actions
    def do_undo(self):
        if self.undo and not self.busy:
            self.bgr = self.undo.pop()
            self.dirty = True
            self.canvas.set_bgr(self.bgr)
            self.canvas.set_mode(self.canvas.mode)
            self._update_buttons()

    def start_over(self):
        orig = imageio.Photo(self.item.src)
        self._push(orig.bgr)

    def save(self):
        if self.busy:
            return
        if self.slider.value():
            self.apply_angle()
        if self.dirty:
            alpha = self.photo.alpha if (self.photo.alpha is not None and
                                         self.photo.alpha.shape[:2] == self.bgr.shape[:2]) else None
            self.session.save_manual(self.item, self.photo, self.bgr, alpha, "Edited by hand")
        self.closed.emit(self.dirty)

    def cancel(self):
        if self.busy:
            return
        if self.dirty or self.slider.value():
            r = QMessageBox.question(self, APP_NAME, "Save your changes to this photo?",
                                     QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                return
            if r == QMessageBox.Save:
                return self.save()
        self.closed.emit(False)

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key_Escape:
            self.cancel()
        elif k == Qt.Key_BracketLeft:
            self.brush.setValue(int(self.brush.value() * 0.8))
        elif k == Qt.Key_BracketRight:
            self.brush.setValue(int(self.brush.value() * 1.25) + 1)
        elif k in (Qt.Key_Less, Qt.Key_Comma) and self.canvas.mode == "straighten":
            self.slider.setValue(self.slider.value() - 1)
        elif k in (Qt.Key_Greater, Qt.Key_Period) and self.canvas.mode == "straighten":
            self.slider.setValue(self.slider.value() + 1)
        elif k == Qt.Key_Z:
            self.canvas.toggle_zoom()
        else:
            super().keyPressEvent(e)


# --------------------------------------------------------------------------- USB dialog
class UsbDialog(QDialog):
    def __init__(self, parent, drives: list[usb.Drive], need_bytes: int, qs: QSettings, preselect: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Save to USB")
        self.setMinimumWidth(560)
        self.qs = qs
        self.drives = drives
        self.need = need_bytes
        lay = QVBoxLayout(self)

        form = QFormLayout()
        self.drive = QComboBox()
        for d in drives:
            self.drive.addItem(d.title, d.root)
        if preselect:
            i = self.drive.findData(preselect)
            if i >= 0:
                self.drive.setCurrentIndex(i)
        self.drive.currentIndexChanged.connect(self.drive_changed)
        form.addRow("USB drive:", self.drive)
        self.label = QLineEdit()
        self.label.setMaxLength(11)
        self.label.setPlaceholderText("Up to 11 letters")
        form.addRow("Name the USB:", self.label)
        self.space = QLabel()
        form.addRow("", self.space)
        self.subfolder = QLineEdit(qs.value("usb_folder", "Photos"))
        form.addRow("Folder on USB:", self.subfolder)
        lay.addLayout(form)

        self.chk_contact = QCheckBox("Add an 'IF FOUND - CONTACT INFO' file to the USB")
        self.chk_contact.setChecked(True)
        lay.addWidget(self.chk_contact)

        pbox = QGroupBox("Photographer (remembered for next time)")
        pf = QFormLayout(pbox)
        self.p = {}
        for key in ("Name", "Business", "Phone", "Email"):
            e = QLineEdit(qs.value(f"ph_{key}", ""))
            pf.addRow(key + ":", e)
            self.p[key] = e
        cbox = QGroupBox("Customer")
        cf = QFormLayout(cbox)
        self.c = {}
        for key in ("Name", "Phone", "Email", "Event / order"):
            e = QLineEdit()
            cf.addRow(key + ":", e)
            self.c[key] = e
        self.c["Name"].textChanged.connect(self.suggest_label)
        lay.addWidget(pbox)
        lay.addWidget(cbox)

        bb = QDialogButtonBox()
        self.ok = bb.addButton("Save photos to USB", QDialogButtonBox.AcceptRole)
        self.ok.setObjectName("primary")
        bb.addButton("Cancel", QDialogButtonBox.RejectRole)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.drive_changed()

    def selected(self) -> usb.Drive:
        root = self.drive.currentData()
        return next(d for d in self.drives if d.root == root)

    def drive_changed(self):
        d = self.selected()
        self.label.setText(d.label)
        fits = d.free >= self.need * 1.02
        self.space.setText(f"Photos need {self.need / 1e9:.2f} GB  -  USB has {d.free / 1e9:.2f} GB free"
                           + ("" if fits else "   NOT ENOUGH SPACE"))
        self.space.setStyleSheet("" if fits else f"color:{COLORS[R]};font-weight:bold;")
        self.ok.setEnabled(fits)

    def suggest_label(self, text):
        if not self.label.isModified():
            self.label.setText(usb.clean_label(text))

    def values(self):
        ph = {k: e.text().strip() for k, e in self.p.items()}
        for k, v in ph.items():
            self.qs.setValue(f"ph_{k}", v)
        self.qs.setValue("usb_folder", self.subfolder.text().strip() or "Photos")
        cu = {k: e.text().strip() for k, e in self.c.items()}
        return self.selected(), self.label.text().strip(), self.subfolder.text().strip() or "Photos", \
            self.chk_contact.isChecked(), ph, cu


# --------------------------------------------------------------------------- main window
class Main(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {VERSION}")
        self.resize(1400, 900)
        self.qs = QSettings(APP_NAME, APP_NAME)
        self.session: Session | None = None
        self.worker = None
        self.update_url = ""

        central = QWidget()
        v = QVBoxLayout(central)
        v.setContentsMargins(0, 0, 0, 0)
        self.update_bar = QPushButton()
        self.update_bar.setStyleSheet("background:#2f6fed;border-radius:0;padding:10px;font-weight:bold;")
        self.update_bar.clicked.connect(self.install_update)
        self.update_bar.hide()
        v.addWidget(self.update_bar)
        self.stack = QStackedWidget()
        v.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        self.jobs_page = JobsPage(self.qs)
        self.new_page = NewJobPage(self.qs)
        self.progress_page = ProgressPage()
        self.review_page = ReviewPage()
        self.editor_page = EditorPage()
        for p in (self.jobs_page, self.new_page, self.progress_page, self.review_page, self.editor_page):
            self.stack.addWidget(p)

        self.jobs_page.new_job.connect(self.show_new)
        self.jobs_page.open_job.connect(self.open_job)
        self.jobs_page.usb_job.connect(self.usb_from_list)
        self.jobs_page.check_updates.connect(lambda: self.check_updates(manual=True))
        self.new_page.back.connect(self.show_jobs)
        self.new_page.start.connect(self.start_job)
        self.progress_page.stop.connect(self.stop_job)
        self.review_page.export_usb.connect(lambda: self.export_usb())
        self.review_page.export_folder.connect(self.export_folder)
        self.review_page.to_jobs.connect(self.show_jobs)
        self.review_page.edit.connect(self.edit_photo)
        self.editor_page.closed.connect(self.editor_closed)

        # USB watcher
        self.known_drives = {d.root for d in usb.small_usb_drives()}
        self.usb_timer = QTimer(self)
        self.usb_timer.timeout.connect(self.poll_usb)
        self.usb_timer.start(2000)
        self.asking = False

        self.show_jobs()
        self.check_updates(manual=False)

    # ---------- updates
    def check_updates(self, manual: bool):
        self._checker = UpdateChecker()
        self._checker.found.connect(self.show_update)
        if manual:
            self._checker.none.connect(lambda err: QMessageBox.information(
                self, APP_NAME, f"You have the latest version ({VERSION})." if not err else
                "Couldn't check for updates. Is the computer connected to the internet?"))
        self._checker.start()

    def show_update(self, ver, url):
        self.update_url = url
        self.update_bar.setText(f"A new version ({ver}) is ready.  Click here to update now  "
                                f"(takes about a minute, the app reopens by itself)")
        self.update_bar.show()

    def install_update(self):
        url = self.update_url
        if not url.lower().endswith(".exe"):
            QDesktopServices.openUrl(QUrl(url))
            return
        if self.worker:
            QMessageBox.information(self, APP_NAME, "Wait for the photos to finish first, or press Stop.")
            return
        dest = os.path.join(tempfile.gettempdir(), os.path.basename(url))
        dlg = QProgressDialog("Downloading the update...", "Cancel", 0, 100, self)
        dlg.setWindowTitle(APP_NAME)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        state = {"cancel": False}
        dlg.canceled.connect(lambda: state.update(cancel=True))

        def fetch():
            def prog(done, total):
                if state["cancel"]:
                    raise RuntimeError("cancelled")
                QTimer.singleShot(0, lambda: dlg.setValue(int(done * 100 / total) if total else 0))
            return updater.download(url, dest, prog)

        self._dl = FuncWorker(fetch)

        def finished(res):
            dlg.close()
            if isinstance(res, Exception):
                if not state["cancel"]:
                    QMessageBox.warning(self, APP_NAME, f"The update couldn't download:\n{res}")
                return
            if self.session:
                self.session.save()
            QMessageBox.information(self, APP_NAME, "Installing the update now. PhotoSort will close and "
                                    "open again by itself in about a minute.")
            updater.run_installer(res)
            QApplication.quit()

        self._dl.result.connect(finished)
        self._dl.start()

    # ---------- pages
    def show_jobs(self):
        if self.session:
            self.session.save()
        self.jobs_page.refresh()
        self.stack.setCurrentWidget(self.jobs_page)

    def show_new(self):
        self.new_page.reset()
        self.stack.setCurrentWidget(self.new_page)

    # ---------- jobs
    def start_job(self, folder, settings: Settings):
        work = folder.rstrip("/\\") + " - PhotoSort"
        if os.path.exists(os.path.join(work, "session.json")):
            r = QMessageBox.question(self, APP_NAME, "This folder was already worked on.\n\n"
                                     "Yes = continue where you left off\nNo = start over",
                                     QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
            if r == QMessageBox.Cancel:
                return
            if r == QMessageBox.Yes:
                return self.open_job(work)
            shutil.rmtree(work, ignore_errors=True)
        self.session = Session(folder, work, settings)
        self.session.scan()
        self.session.save()
        remember_job(self.qs, work)
        self.run_processing()

    def open_job(self, work):
        try:
            self.session = Session.load(work)
        except Exception:
            QMessageBox.warning(self, APP_NAME, "That job couldn't be opened.")
            return
        remember_job(self.qs, work)
        self.run_processing()

    def run_processing(self):
        todo = [i for i in self.session.items if not i.status]
        if not todo:
            return self.to_review()
        self.progress_page.begin(len(todo))
        self.stack.setCurrentWidget(self.progress_page)
        self.worker = ProcessWorker(self.session, todo)
        self.worker.progress.connect(self.progress_page.update)
        self.worker.done.connect(self.processing_done)
        self.worker.start()

    def stop_job(self):
        if self.worker:
            self.worker.stop()

    def processing_done(self, finished):
        self.worker = None
        if finished:
            self.to_review()
        else:
            self.show_jobs()

    def to_review(self):
        self.review_page.load(self.session)
        self.stack.setCurrentWidget(self.review_page)

    # ---------- editor
    def edit_photo(self, item):
        try:
            self.editor_page.open(self.session, item)
        except Exception as e:
            QMessageBox.warning(self, APP_NAME, f"Couldn't open this photo for editing:\n{e}")
            return
        self.stack.setCurrentWidget(self.editor_page)

    def editor_closed(self, saved):
        self.stack.setCurrentWidget(self.review_page)
        self.review_page.refresh()
        self.review_page.setFocus()

    # ---------- export
    def greens(self):
        return [i for i in self.session.items if i.status == G]

    def ready_to_export(self) -> bool:
        if not self.session:
            return False
        c = self.session.counts()
        if c[""]:
            QMessageBox.information(self, APP_NAME, "This job isn't finished yet. Open it to let it finish first.")
            return False
        if c[Y]:
            QMessageBox.information(self, APP_NAME, f"There are still {c[Y]} 'not sure' (yellow) photos.\n\n"
                                    "Press ENTER to keep or BACKSPACE to trash each one, then save.")
            self.to_review()
            self.review_page.next_yellow()
            return False
        if not c[G]:
            QMessageBox.information(self, APP_NAME, "There are no 'keep' (green) photos to save.")
            return False
        return True

    def need_bytes(self):
        return sum(os.path.getsize(self.session.display_path(i)) for i in self.greens())

    def run_export(self, dest, after=None):
        items = self.greens()
        dlg = QProgressDialog("Saving photos...", "Cancel", 0, len(items), self)
        dlg.setWindowTitle(APP_NAME)
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        w = ExportWorker(self.session, items, dest)
        self._export_worker = w

        def prog(n, total, name):
            dlg.setValue(n)
            dlg.setLabelText(f"Saving {n} of {total}\n{name}")

        def fin(err):
            dlg.close()
            if err == "cancelled":
                QMessageBox.information(self, APP_NAME, "Saving was cancelled. Some photos may already be copied.")
            elif err:
                QMessageBox.warning(self, APP_NAME, f"Something went wrong while saving:\n{err}")
            elif after:
                after()
            if self.stack.currentWidget() is self.review_page:
                self.review_page.refresh(reload_image=False)
            elif self.stack.currentWidget() is self.jobs_page:
                self.jobs_page.refresh()

        dlg.canceled.connect(lambda: setattr(w, "cancelled", True))
        w.progress.connect(prog)
        w.done.connect(fin)
        w.start()

    def _mark_saved(self, where):
        self.session.exported = f"{where}, {datetime.datetime.now().strftime('%b %d %I:%M %p')}"
        self.session.save()

    def export_folder(self):
        if not self.ready_to_export():
            return
        d = QFileDialog.getExistingDirectory(self, "Save the 'keep' photos to...")
        if d:
            n = len(self.greens())

            def after():
                self._mark_saved("folder")
                QMessageBox.information(self, APP_NAME, f"Done! {n} photos saved to:\n{d}")
            self.run_export(d, after)

    def usb_from_list(self, work):
        try:
            self.session = Session.load(work)
        except Exception:
            return
        self.export_usb()

    def export_usb(self, preselect: str = ""):
        if not self.ready_to_export():
            return
        drives = usb.small_usb_drives()
        if not drives:
            QMessageBox.information(self, APP_NAME, "Plug in a USB drive (32 GB or smaller) and try again.")
            return
        dlg = UsbDialog(self, drives, self.need_bytes(), self.qs, preselect)
        if dlg.exec() != QDialog.Accepted:
            return
        drive, label, folder, add_contact, ph, cu = dlg.values()
        dest = os.path.join(drive.root, folder)

        def after():
            notes = []
            if add_contact:
                try:
                    with open(os.path.join(drive.root, usb.CONTACT_FILE), "w", encoding="utf-8", newline="") as f:
                        f.write(usb.contact_text(ph, cu))
                except OSError as e:
                    notes.append(f"Couldn't write the contact file ({e}).")
            if label and label != drive.label and not usb.rename(drive, label):
                notes.append("Couldn't rename the USB (Windows may need the drive not to be in use).")
            self._mark_saved(f"USB {label or drive.label}")
            n = len(self.greens())
            msg = f"Done! {n} photos saved to the USB.\n\n" + "\n".join(notes)
            r = QMessageBox.question(self, APP_NAME, msg + "\nSafely eject the USB now?",
                                     QMessageBox.Yes | QMessageBox.No)
            if r == QMessageBox.Yes:
                usb.eject(drive)
                QMessageBox.information(self, APP_NAME, "You can unplug the USB now.")

        self.run_export(dest, after)

    def poll_usb(self):
        now = {d.root: d for d in usb.small_usb_drives()}
        new = [d for r, d in now.items() if r not in self.known_drives]
        self.known_drives = set(now)
        page = self.stack.currentWidget()
        if not new or self.asking or page not in (self.review_page, self.jobs_page):
            return
        if page is self.jobs_page:
            r = self.jobs_page.table.currentRow()
            if not (0 <= r < len(self.jobs_page.dirs)):
                return
            try:
                self.session = Session.load(self.jobs_page.dirs[r])
            except Exception:
                return
        d = new[0]
        self.asking = True
        try:
            r = QMessageBox.question(self, APP_NAME, f"USB drive plugged in:\n{d.title}\n\n"
                                     f"Save the 'keep' (green) photos of '{self.session.name}' to it?",
                                     QMessageBox.Yes | QMessageBox.No)
            if r == QMessageBox.Yes:
                self.export_usb(d.root)
        finally:
            self.asking = False

    def closeEvent(self, e):
        if self.worker:
            self.worker.stop()
            self.worker.wait(5000)
        if self.session:
            self.session.save()
        super().closeEvent(e)


def main():
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyleSheet(STYLE)
    w = Main()
    w.show()
    sys.exit(app.exec())
