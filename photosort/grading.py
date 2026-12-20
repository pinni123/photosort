"""Automatic green / yellow / red sorting.

Checks: too dark (flash didn't fire), washed out, blurry, too crooked, picture of nothing.
`strictness` 1..5 (3 = normal) shifts every threshold.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

GREEN, YELLOW, RED = "green", "yellow", "red"
ORDER = [RED, YELLOW, GREEN]


@dataclass
class Grade:
    status: str
    reasons: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)


def _sharpness(gray: np.ndarray) -> float:
    """Sharpness of the sharpest part of the photo (so blurry backgrounds don't count against it)."""
    lap = cv2.Laplacian(gray, cv2.CV_32F)
    h, w = gray.shape
    th, tw = max(1, h // 6), max(1, w // 6)
    vals = []
    for y in range(0, h - th + 1, th):
        for x in range(0, w - tw + 1, tw):
            vals.append(float(lap[y:y + th, x:x + tw].var()))
    vals.sort()
    return vals[int(len(vals) * 0.9)] if vals else 0.0


def analyze(bgr: np.ndarray, tilt: float | None, strictness: int = 3, max_fix_deg: float = 10.0,
            tilt_conf: float = 1.0) -> Grade:
    h, w = bgr.shape[:2]
    scale = 1000.0 / max(h, w)
    small = cv2.resize(bgr, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA) if scale < 1 else bgr
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

    mean = float(gray.mean())
    dark_frac = float((gray < 25).mean())
    bright_frac = float((gray > 250).mean())
    std = float(gray.std())
    sharp = _sharpness(gray)
    edges = cv2.Canny(gray, 50, 150)
    edge_density = float((edges > 0).mean())

    k = {1: 0.6, 2: 0.8, 3: 1.0, 4: 1.25, 5: 1.5}.get(int(strictness), 1.0)
    reasons_red, reasons_yel = [], []

    # Too dark / flash didn't fire
    if mean < 28 * k or dark_frac > min(0.95, 0.80 / k):
        reasons_red.append("Too dark - flash may not have fired")
    elif mean < 60 * k or dark_frac > min(0.9, 0.5 / k):
        reasons_yel.append("On the dark side")

    # Washed out
    if bright_frac > min(0.95, 0.70 / k) or mean > 245:
        reasons_red.append("Washed out / overexposed")
    elif bright_frac > min(0.9, 0.30 / k):
        reasons_yel.append("Some parts too bright")

    # Picture of nothing
    if std < 10 * k and edge_density < 0.004 * k:
        reasons_red.append("Nothing in the picture")
    elif edge_density < 0.012 * k and std < 25 * k:
        reasons_yel.append("Very little in the picture")

    # Blurry
    if sharp < 8 * k:
        reasons_red.append("Blurry")
    elif sharp < 45 * k:
        reasons_yel.append("Might be a bit blurry")

    # Crooked
    if tilt is not None:
        if abs(tilt) > max_fix_deg and tilt_conf >= 0.3:
            reasons_red.append(f"Too crooked ({abs(tilt):.0f} degrees)")
        elif abs(tilt) > max_fix_deg:
            reasons_yel.append(f"Looks very crooked ({abs(tilt):.0f} degrees) - not changed")
        elif abs(tilt) > max_fix_deg * 0.6:
            reasons_yel.append(f"Was quite crooked ({abs(tilt):.0f} degrees) - straightened")

    metrics = dict(mean=round(mean, 1), dark=round(dark_frac, 3), bright=round(bright_frac, 3),
                   std=round(std, 1), sharp=round(sharp, 1), edges=round(edge_density, 4),
                   tilt=None if tilt is None else round(tilt, 2))
    if reasons_red:
        return Grade(RED, reasons_red, metrics)
    if reasons_yel:
        return Grade(YELLOW, reasons_yel, metrics)
    return Grade(GREEN, [], metrics)
