"""Photo viewer (sharp on any screen, zoom to 100%) and the hand-editing canvas."""
from __future__ import annotations

import math

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (QBrush, QColor, QImage, QImageIOHandler, QImageReader, QPainter, QPainterPath,
                           QPen, QPixmap)
from PySide6.QtWidgets import QGraphicsPixmapItem, QGraphicsScene, QGraphicsView

from . import straighten


def read_image(path: str, max_w: int = 0, max_h: int = 0) -> tuple[QImage, QImage | None]:
    """Return (image, full_size) - scaled for speed when max given. Camera rotation applied."""
    r = QImageReader(path)
    r.setAutoTransform(True)
    sz = r.size()
    try:
        rot = bool(r.transformation() & QImageIOHandler.Transformation.TransformationRotate90)
    except Exception:
        rot = False
    full = (sz.height(), sz.width()) if rot else (sz.width(), sz.height())
    if max_w and max_h and sz.isValid() and (full[0] > max_w or full[1] > max_h):
        s = min(max_w / full[0], max_h / full[1])
        r.setScaledSize(sz * s)
    return r.read(), full


def bgr_to_qimage(bgr: np.ndarray) -> QImage:
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    return QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888).copy()


class PhotoView(QGraphicsView):
    """Shows a photo fitted to the window, sharp on high-resolution screens.
    Mouse wheel / double-click zooms; full resolution is loaded when zooming in."""
    zoomed = Signal(bool)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setRenderHints(QPainter.SmoothPixmapTransform | QPainter.Antialiasing)
        self.setBackgroundBrush(QColor("#0e0f11"))
        self.setFrameShape(QGraphicsView.NoFrame)
        self.setFocusPolicy(Qt.NoFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.item = QGraphicsPixmapItem()
        self.item.setTransformationMode(Qt.SmoothTransformation)
        self.scene().addItem(self.item)
        self.path = ""
        self.full_size = (1, 1)
        self.is_full = False
        self.fit = True

    # ---- loading
    def show_path(self, path: str):
        self.path = path
        dpr = self.devicePixelRatioF()
        img, full = read_image(path, int(self.viewport().width() * dpr), int(self.viewport().height() * dpr))
        self._set(img, full, img.width() >= full[0])

    def show_image(self, img: QImage):
        self.path = ""
        self._set(img, (img.width(), img.height()), True)

    def _set(self, img: QImage, full, is_full):
        self.full_size = full
        self.is_full = is_full
        self.item.setPixmap(QPixmap.fromImage(img))
        self.item.setScale(full[0] / max(1, img.width()))  # scene units = real photo pixels
        self.scene().setSceneRect(QRectF(0, 0, full[0], full[1]))
        self.fit_view()

    def _load_full(self):
        if self.is_full or not self.path:
            return
        img, full = read_image(self.path)
        self.item.setPixmap(QPixmap.fromImage(img))
        self.item.setScale(1.0)
        self.is_full = True

    # ---- zoom
    def fit_view(self):
        self.fit = True
        self.resetTransform()
        self.fitInView(self.scene().sceneRect(), Qt.KeepAspectRatio)
        self.setDragMode(QGraphicsView.NoDrag)
        self.zoomed.emit(False)

    def zoom_100(self, at: QPointF | None = None):
        self._load_full()
        self.fit = False
        dpr = self.devicePixelRatioF()
        self.resetTransform()
        self.scale(1 / dpr, 1 / dpr)  # one photo pixel = one screen pixel
        if at is not None:
            self.centerOn(at)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.zoomed.emit(True)

    def toggle_zoom(self, at: QPointF | None = None):
        if self.fit:
            self.zoom_100(at)
        else:
            self.fit_view()

    def wheelEvent(self, e):
        f = 1.25 if e.angleDelta().y() > 0 else 0.8
        if self.fit and f < 1:
            return
        self._load_full()
        self.fit = False
        self.scale(f, f)
        if self.transform().m11() * max(self.full_size) < max(self.viewport().width(), self.viewport().height()):
            self.fit_view()
        else:
            self.setDragMode(QGraphicsView.ScrollHandDrag)
            self.zoomed.emit(True)

    def mouseDoubleClickEvent(self, e):
        self.toggle_zoom(self.mapToScene(e.position().toPoint()))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.fit:
            self.fitInView(self.scene().sceneRect(), Qt.KeepAspectRatio)


class EditCanvas(PhotoView):
    """Editing canvas. Modes: 'move' (pan/zoom), 'straighten' (grid + crop preview), 'erase' (brush)."""
    stroke_done = Signal(object)  # full-resolution mask (uint8)

    def __init__(self):
        super().__init__()
        self.mode = "move"
        self.angle = 0.0
        self.brush_screen = 40   # brush size in screen pixels
        self.mask_scale = 1.0
        self.mask = None
        self.overlay = QGraphicsPixmapItem()
        self.overlay.setOpacity(0.55)
        self.overlay.setZValue(2)
        self.scene().addItem(self.overlay)
        self.crop_shade = self.scene().addPath(QPainterPath(), QPen(Qt.NoPen), QBrush(QColor(0, 0, 0, 150)))
        self.crop_shade.setZValue(3)
        self.cursor_ring = self.scene().addEllipse(0, 0, 10, 10, QPen(QColor("white"), 0))
        self.cursor_ring.setZValue(4)
        self.cursor_ring.hide()
        self.painting = False
        self.last = None
        self.setMouseTracking(True)

    def set_bgr(self, bgr: np.ndarray):
        self.show_image(bgr_to_qimage(bgr))
        h, w = bgr.shape[:2]
        self.item.setTransformOriginPoint(w / 2, h / 2)
        self.mask_scale = min(1.0, 3000.0 / max(h, w))
        self.clear_mask()
        self.set_angle(0.0)

    # ---- straighten preview
    def set_angle(self, deg: float):
        self.angle = deg
        self.item.setRotation(deg)
        self._update_crop()
        self.viewport().update()

    def _update_crop(self):
        w, h = self.full_size
        path = QPainterPath()
        if self.mode == "straighten" and abs(self.angle) > 0.01:
            cw, ch = straighten._largest_rect(w, h, math.radians(abs(self.angle)))
            path.addRect(QRectF(-w, -h, 3 * w, 3 * h))
            inner = QPainterPath()
            inner.addRect(QRectF((w - cw) / 2, (h - ch) / 2, cw, ch))
            path = path.subtracted(inner)
        self.crop_shade.setPath(path)

    def set_mode(self, mode: str):
        self.mode = mode
        self.setDragMode(QGraphicsView.ScrollHandDrag if mode == "move" and not self.fit else QGraphicsView.NoDrag)
        self.cursor_ring.setVisible(False)
        self.setCursor(Qt.BlankCursor if mode == "erase" else Qt.ArrowCursor)
        self._update_crop()
        self.viewport().update()

    def drawForeground(self, painter, rect):
        if self.mode != "straighten":
            return
        w, h = self.full_size
        painter.setPen(QPen(QColor(255, 255, 255, 110), 0))
        n = 8
        for i in range(1, n):
            painter.drawLine(QPointF(w * i / n, 0), QPointF(w * i / n, h))
            painter.drawLine(QPointF(0, h * i / n), QPointF(w, h * i / n))

    # ---- eraser brush
    def clear_mask(self):
        w, h = self.full_size
        mw, mh = max(1, int(w * self.mask_scale)), max(1, int(h * self.mask_scale))
        self.mask = np.zeros((mh, mw), np.uint8)
        self._show_mask()

    def _show_mask(self):
        mh, mw = self.mask.shape
        rgba = np.zeros((mh, mw, 4), np.uint8)
        rgba[..., 0] = 255
        rgba[..., 3] = self.mask
        img = QImage(rgba.data, mw, mh, 4 * mw, QImage.Format_RGBA8888).copy()
        self.overlay.setPixmap(QPixmap.fromImage(img))
        self.overlay.setScale(1.0 / self.mask_scale)

    @property
    def brush(self) -> float:
        """Brush size in photo pixels (stays the same size on screen at any zoom)."""
        return self.brush_screen / max(1e-6, self.transform().m11())

    def _paint(self, p: QPointF):
        s = self.mask_scale
        r = max(1, int(self.brush / 2 * s))
        pt = (int(p.x() * s), int(p.y() * s))
        if self.last is not None:
            cv2.line(self.mask, self.last, pt, 255, 2 * r, cv2.LINE_AA)
        cv2.circle(self.mask, pt, r, 255, -1, cv2.LINE_AA)
        self.last = pt
        self._show_mask()

    def _ring(self, p: QPointF):
        r = self.brush / 2
        self.cursor_ring.setRect(p.x() - r, p.y() - r, 2 * r, 2 * r)
        self.cursor_ring.setVisible(True)

    def mousePressEvent(self, e):
        if self.mode == "erase" and e.button() == Qt.LeftButton:
            self.painting = True
            self.last = None
            self._paint(self.mapToScene(e.position().toPoint()))
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self.mode == "erase":
            p = self.mapToScene(e.position().toPoint())
            self._ring(p)
            if self.painting:
                self._paint(p)
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self.mode == "erase" and self.painting:
            self.painting = False
            self.last = None
            w, h = self.full_size
            full = cv2.resize(self.mask, (w, h), interpolation=cv2.INTER_LINEAR)
            self.stroke_done.emit((full > 60).astype(np.uint8) * 255)
            return
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        if self.mode == "move":
            super().mouseDoubleClickEvent(e)

    def leaveEvent(self, e):
        self.cursor_ring.setVisible(False)
        super().leaveEvent(e)
