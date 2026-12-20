"""PhotoSort - the window people use."""
from __future__ import annotations

import os
import shutil
import sys
import threading
import time

from PySide6.QtCore import QObject, QSettings, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImageIOHandler, QImageReader, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QFrame, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMainWindow,
                               QMessageBox, QProgressBar, QProgressDialog, QPushButton, QSizePolicy,
                               QStackedWidget, QVBoxLayout, QWidget)

from . import ai, grading, imageio, updater, usb
from .pipeline import Session, Settings
from .version import APP_NAME, VERSION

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
QProgressBar { border: 1px solid #444; border-radius: 8px; text-align: center; height: 28px; }
QProgressBar::chunk { background: #2f6fed; border-radius: 8px; }
"""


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


class UpdateChecker(QObject):
    found = Signal(str, str)

    def start(self):
        def go():
            try:
                r = updater.check()
                if r:
                    self.found.emit(*r)
            except Exception:
                pass
        threading.Thread(target=go, daemon=True).start()


# --------------------------------------------------------------------------- pages
def big_label(text, size=15, bold=False):
    l = QLabel(text)
    l.setStyleSheet(f"font-size:{int(size * 1.4)}px;" + ("font-weight:bold;" if bold else ""))
    l.setWordWrap(True)
    return l


class StartPage(QWidget):
    start = Signal(str, object)
    resume = Signal(str)

    def __init__(self, settings: QSettings):
        super().__init__()
        self.qs = settings
        self.folder = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(120, 50, 120, 40)
        lay.addWidget(big_label(APP_NAME, 26, True))
        lay.addWidget(big_label("Pick a folder of photos. They get straightened, cleaned up and sorted into "
                                "Keep / Not sure / Trash. Your original photos are never changed.", 13))

        row = QHBoxLayout()
        self.pick = QPushButton("Choose photo folder...")
        self.pick.setObjectName("primary")
        self.pick.clicked.connect(self.choose)
        self.folder_lbl = big_label("No folder chosen", 13)
        row.addWidget(self.pick)
        row.addWidget(self.folder_lbl, 1)
        lay.addLayout(row)

        box = QGroupBox("What to do")
        form = QVBoxLayout(box)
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
        r3 = QHBoxLayout()
        r3.addWidget(QLabel("How picky the sorting is:"))
        self.strict = QComboBox()
        self.strict.addItems(["1 - Very relaxed", "2 - Relaxed", "3 - Normal", "4 - Strict", "5 - Very strict"])
        self.strict.setCurrentIndex(int(self.qs.value("strictness", 3)) - 1)
        r3.addWidget(self.strict)
        r3.addStretch(1)
        form.addLayout(r3)
        lay.addWidget(box)

        row = QHBoxLayout()
        self.go = QPushButton("Start")
        self.go.setObjectName("primary")
        self.go.setMinimumHeight(54)
        self.go.setEnabled(False)
        self.go.clicked.connect(self.on_start)
        reopen = QPushButton("Open an earlier job...")
        reopen.clicked.connect(self.on_resume)
        row.addWidget(self.go, 2)
        row.addWidget(reopen, 1)
        lay.addLayout(row)
        lay.addStretch(1)
        self.check_targets()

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
        st = Settings(straighten=self.chk_straight.isChecked(), remove=self.chk_remove.isChecked() and bool(found),
                      remove_targets=found, strictness=self.strict.currentIndex() + 1)
        for k, v in [("straighten", st.straighten), ("remove", self.chk_remove.isChecked()),
                     ("targets", self.targets.text()), ("strictness", st.strictness)]:
            self.qs.setValue(k, v)
        self.start.emit(self.folder, st)

    def on_resume(self):
        d = QFileDialog.getExistingDirectory(self, "Choose the '... PhotoSort' job folder", self.qs.value("last_dir", ""))
        if d:
            self.resume.emit(d)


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
        b = QPushButton("Stop (you can continue later)")
        b.clicked.connect(self.stop.emit)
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


class ImageView(QLabel):
    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.setStyleSheet("background:#0e0f11;")


def load_pixmap(path: str, w: int, h: int) -> QPixmap:
    """Load a screen-sized preview quickly (no need to decode 24-megapixel photos fully)."""
    r = QImageReader(path)
    r.setAutoTransform(True)
    sz = r.size()
    try:
        rot = bool(r.transformation() & QImageIOHandler.Transformation.TransformationRotate90)
    except Exception:
        rot = False
    if sz.isValid() and sz.width() > 0 and w > 10 and h > 10:
        box = QSize(h, w) if rot else QSize(w, h)
        if sz.width() > box.width() or sz.height() > box.height():
            sz.scale(box, Qt.KeepAspectRatio)
            r.setScaledSize(sz)
    return QPixmap.fromImage(r.read())


class ReviewPage(QWidget):
    export_usb = Signal()
    export_folder = Signal()
    new_job = Signal()

    def __init__(self):
        super().__init__()
        self.session: Session | None = None
        self.view: list[int] = []
        self.pos = 0
        self.cache: dict[tuple, QPixmap] = {}
        self.show_original = False
        self.setFocusPolicy(Qt.StrongFocus)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        top = QHBoxLayout()
        self.name = big_label("", 15, True)
        self.counts = QLabel()
        self.counts.setTextFormat(Qt.RichText)
        self.filter = QComboBox()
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
        self.img = ImageView()
        mid.addWidget(self.left)
        mid.addWidget(self.img, 1)
        mid.addWidget(self.right)
        lay.addLayout(mid, 1)

        self.status = big_label("", 20, True)
        self.status.setAlignment(Qt.AlignCenter)
        self.reasons = big_label("", 13)
        self.reasons.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.status)
        lay.addWidget(self.reasons)

        bottom = QHBoxLayout()
        hint = big_label("Arrows = next / back    ENTER = move up (Trash > Not sure > Keep)    "
                         "BACKSPACE = move down    hold SPACE = see original    Y = next 'not sure'", 11)
        self.btn_next_y = QPushButton("Next 'not sure'")
        self.btn_next_y.clicked.connect(self.next_yellow)
        self.btn_folder = QPushButton("Save to folder...")
        self.btn_folder.clicked.connect(self.export_folder.emit)
        self.btn_usb = QPushButton("Save to USB")
        self.btn_usb.setObjectName("primary")
        self.btn_usb.clicked.connect(self.export_usb.emit)
        btn_new = QPushButton("New job")
        btn_new.clicked.connect(self.new_job.emit)
        bottom.addWidget(hint, 1)
        for b in (self.btn_next_y, self.btn_folder, self.btn_usb, btn_new):
            b.setFocusPolicy(Qt.NoFocus)
            bottom.addWidget(b)
        lay.addLayout(bottom)

    # ---------- data
    def load(self, session: Session):
        self.session = session
        self.cache.clear()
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
        if not self.view:
            return None
        return self.session.items[self.view[self.pos]]

    # ---------- display
    def refresh(self):
        c = self.session.counts()
        self.counts.setText(
            f"<span style='color:{COLORS[G]};font-size:17px'>&#9679; {c[G]} keep</span>&nbsp;&nbsp;"
            f"<span style='color:{COLORS[Y]};font-size:17px'>&#9679; {c[Y]} not sure</span>&nbsp;&nbsp;"
            f"<span style='color:{COLORS[R]};font-size:17px'>&#9679; {c[R]} trash</span>")
        self.btn_usb.setEnabled(c[Y] == 0 and c[G] > 0)
        self.btn_folder.setEnabled(c[Y] == 0 and c[G] > 0)
        tip = f"Decide the {c[Y]} 'not sure' photos first" if c[Y] else ""
        self.btn_usb.setToolTip(tip)
        self.btn_folder.setToolTip(tip)
        self.btn_next_y.setEnabled(c[Y] > 0)
        self.btn_next_y.setText(f"Next 'not sure' ({c[Y]} left)" if c[Y] else "All decided")

        it = self.current()
        if not it:
            self.name.setText("No photos in this view")
            self.img.clear()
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
        self.show_pic()
        QTimer.singleShot(30, self.preload)

    def _pix(self, it, original=False):
        path = it.src if original else self.session.display_path(it)
        w, h = self.img.width(), self.img.height()
        key = (path, w, h)
        if key not in self.cache:
            if len(self.cache) > 12:
                self.cache.pop(next(iter(self.cache)))
            self.cache[key] = load_pixmap(path, w, h)
        return self.cache[key]

    def show_pic(self):
        it = self.current()
        if it:
            self.img.setPixmap(self._pix(it, self.show_original))

    def preload(self):
        for d in (1, -1, 2):
            p = self.pos + d
            if 0 <= p < len(self.view):
                self._pix(self.session.items[self.view[p]])

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.session:
            QTimer.singleShot(0, self.show_pic)

    # ---------- actions
    def move(self, d):
        if self.view:
            self.pos = max(0, min(len(self.view) - 1, self.pos + d))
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
            self.refresh()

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

        central = QWidget()
        v = QVBoxLayout(central)
        v.setContentsMargins(0, 0, 0, 0)
        self.update_bar = QPushButton()
        self.update_bar.setStyleSheet("background:#2f6fed;border-radius:0;padding:8px;font-weight:bold;")
        self.update_bar.hide()
        v.addWidget(self.update_bar)
        self.stack = QStackedWidget()
        v.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        self.start_page = StartPage(self.qs)
        self.progress_page = ProgressPage()
        self.review_page = ReviewPage()
        for p in (self.start_page, self.progress_page, self.review_page):
            self.stack.addWidget(p)
        self.start_page.start.connect(self.start_job)
        self.start_page.resume.connect(self.resume_job)
        self.progress_page.stop.connect(self.stop_job)
        self.review_page.export_usb.connect(lambda: self.export_usb())
        self.review_page.export_folder.connect(self.export_folder)
        self.review_page.new_job.connect(lambda: self.stack.setCurrentWidget(self.start_page))

        # USB watcher
        self.known_drives = {d.root for d in usb.small_usb_drives()}
        self.usb_timer = QTimer(self)
        self.usb_timer.timeout.connect(self.poll_usb)
        self.usb_timer.start(2000)
        self.asking = False

        self.checker = UpdateChecker()
        self.checker.found.connect(self.show_update)
        self.checker.start()

    # ---------- updates
    def show_update(self, ver, url):
        self.update_bar.setText(f"A new version ({ver}) is available - click to download")
        self.update_bar.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(url)))
        self.update_bar.show()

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
                return self.resume_job(work)
            shutil.rmtree(work, ignore_errors=True)
        self.session = Session(folder, work, settings)
        self.session.scan()
        self.session.save()
        self.run_processing()

    def resume_job(self, work):
        try:
            self.session = Session.load(work)
        except Exception:
            QMessageBox.warning(self, APP_NAME, "That folder isn't a PhotoSort job.\n"
                                "Pick the folder whose name ends in ' - PhotoSort'.")
            return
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
            QMessageBox.information(self, APP_NAME, "Stopped. Use 'Open an earlier job' to continue later.")
            self.stack.setCurrentWidget(self.start_page)

    def to_review(self):
        self.review_page.load(self.session)
        self.stack.setCurrentWidget(self.review_page)

    # ---------- export
    def greens(self):
        return [i for i in self.session.items if i.status == G]

    def ready_to_export(self) -> bool:
        if not self.session:
            return False
        c = self.session.counts()
        if c[Y]:
            QMessageBox.information(self, APP_NAME, f"There are still {c[Y]} 'not sure' (yellow) photos.\n\n"
                                    "Press ENTER to keep or BACKSPACE to trash each one, then save.")
            self.stack.setCurrentWidget(self.review_page)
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
            self.review_page.refresh()

        dlg.canceled.connect(lambda: setattr(w, "cancelled", True))
        w.progress.connect(prog)
        w.done.connect(fin)
        w.start()

    def export_folder(self):
        if not self.ready_to_export():
            return
        d = QFileDialog.getExistingDirectory(self, "Save the 'keep' photos to...")
        if d:
            n = len(self.greens())
            self.run_export(d, lambda: QMessageBox.information(self, APP_NAME, f"Done! {n} photos saved to:\n{d}"))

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
        if not new or self.asking or self.stack.currentWidget() is not self.review_page:
            return
        d = new[0]
        self.asking = True
        try:
            r = QMessageBox.question(self, APP_NAME, f"USB drive plugged in:\n{d.title}\n\n"
                                     "Save the 'keep' (green) photos to it?", QMessageBox.Yes | QMessageBox.No)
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
