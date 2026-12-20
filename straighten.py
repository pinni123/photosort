"""Auto-straighten: find the horizon / straight lines and level the photo."""
from __future__ import annotations

import math

import cv2
import numpy as np


def detect_tilt(bgr: np.ndarray, search_deg: float = 15.0) -> tuple[float | None, float]:
    """Return (tilt in degrees, confidence 0..1). None when not sure (photo is left alone).

    Uses straight edges in the scene (walls, door frames, horizons). Vertical edges count
    double because they are less affected by perspective.
    """
    h, w = bgr.shape[:2]
    s = 1000.0 / max(h, w)
    small = cv2.resize(bgr, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA) if s < 1 else bgr
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    sh, sw = gray.shape
    try:
        lines = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(gray)[0]
    except cv2.error:
        lines = None
    if lines is None:
        edges = cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 50, 150)
        lines = cv2.HoughLinesP(edges, 1, np.pi / 720, 50, minLineLength=int(0.06 * min(sh, sw)), maxLineGap=5)
    if lines is None:
        return None, 0.0
    L = np.asarray(lines, dtype=np.float32).reshape(-1, 4)
    dx, dy = L[:, 2] - L[:, 0], L[:, 3] - L[:, 1]
    ln = np.hypot(dx, dy)
    a = (np.degrees(np.arctan2(dy, dx)) + 90) % 180 - 90
    hor = np.abs(a) <= search_deg
    ver = np.abs(np.abs(a) - 90) <= search_deg
    dev = np.where(hor, a, np.where(a > 0, a - 90, a + 90))
    ok = (hor | ver) & (ln > 0.04 * min(sh, sw))
    dev, ln, isver = dev[ok], ln[ok], (ver & ~hor)[ok]
    if len(dev) < 4:
        return None, 0.0
    wts = ln ** 1.5 * np.where(isver, 2.0, 1.0)
    bins = np.arange(-search_deg, search_deg + 0.25, 0.25)
    hist, _ = np.histogram(dev, bins=bins, weights=wts)
    hist = np.convolve(hist, [1, 2, 3, 4, 3, 2, 1], mode="same")
    peak = bins[int(np.argmax(hist))] + 0.125
    near = np.abs(dev - peak) < 0.75
    est = float(np.average(dev[near], weights=wts[near]))
    support = float(wts[near].sum() / wts.sum())
    amount = float(ln[near].sum() / (sh + sw))
    if support < 0.2 or amount < 1.0:
        return None, support
    return -est, support


def _largest_rect(w: int, h: int, angle_rad: float) -> tuple[int, int]:
    """Largest axis-aligned rectangle (same center) inside a w*h rect rotated by angle."""
    if w <= 0 or h <= 0:
        return 0, 0
    width_is_longer = w >= h
    side_long, side_short = (w, h) if width_is_longer else (h, w)
    sin_a, cos_a = abs(math.sin(angle_rad)), abs(math.cos(angle_rad))
    if side_short <= 2.0 * sin_a * cos_a * side_long or abs(sin_a - cos_a) < 1e-10:
        x = 0.5 * side_short
        wr, hr = (x / sin_a, x / cos_a) if width_is_longer else (x / cos_a, x / sin_a)
    else:
        cos_2a = cos_a * cos_a - sin_a * sin_a
        wr = (w * cos_a - h * sin_a) / cos_2a
        hr = (h * cos_a - w * sin_a) / cos_2a
    return int(wr), int(hr)


def rotate_and_crop(bgr: np.ndarray, tilt_deg: float, alpha: np.ndarray | None = None):
    """Rotate full-resolution image to remove tilt and crop away the empty corners."""
    h, w = bgr.shape[:2]
    # OpenCV: positive angle = counter-clockwise. A positive tilt (CCW scene) needs CW fix.
    m = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), -tilt_deg, 1.0)
    rotated = cv2.warpAffine(bgr, m, (w, h), flags=cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_REFLECT)
    cw, ch = _largest_rect(w, h, math.radians(tilt_deg))
    cw, ch = max(1, min(w, cw - 2)), max(1, min(h, ch - 2))
    x0, y0 = (w - cw) // 2, (h - ch) // 2
    out = rotated[y0:y0 + ch, x0:x0 + cw].copy()
    out_alpha = None
    if alpha is not None:
        ra = cv2.warpAffine(alpha, m, (w, h), flags=cv2.INTER_LINEAR)
        out_alpha = ra[y0:y0 + ch, x0:x0 + cw].copy()
    return out, out_alpha
