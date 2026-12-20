"""Loading and saving photos without losing quality.

- Photos are loaded at full resolution with the camera rotation applied.
- Camera info (EXIF) and the color profile (ICC) are kept.
- JPEGs are saved at quality 98 with full color detail (4:4:4); PNG/TIFF are lossless.
- If a photo needs no edits, the original file is copied byte-for-byte (zero loss).
"""
from __future__ import annotations

import os
import shutil

import cv2
import numpy as np
from PIL import Image, ImageOps

SUPPORTED = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"}


def list_images(folder: str) -> list[str]:
    out = []
    for root, _dirs, files in os.walk(folder):
        for f in files:
            if os.path.splitext(f)[1].lower() in SUPPORTED and not f.startswith("._"):
                out.append(os.path.join(root, f))
    out.sort(key=lambda p: p.lower())
    return out


class Photo:
    """A full-resolution photo plus the metadata needed to save it faithfully."""

    def __init__(self, path: str):
        self.path = path
        with Image.open(path) as im:
            self.format = (im.format or "JPEG").upper()
            self.icc = im.info.get("icc_profile")
            exif = im.getexif()
            self.orientation = int(exif.get(0x0112, 1) or 1)
            if 0x0112 in exif:
                exif[0x0112] = 1  # rotation is baked into the pixels below
            self.exif = exif.tobytes() if len(exif) else None
            im = ImageOps.exif_transpose(im)
            self.has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
            if self.has_alpha:
                rgba = np.asarray(im.convert("RGBA"))
                self.alpha = rgba[:, :, 3].copy()
                self.bgr = cv2.cvtColor(rgba[:, :, :3], cv2.COLOR_RGB2BGR)
            else:
                self.alpha = None
                self.bgr = cv2.cvtColor(np.asarray(im.convert("RGB")), cv2.COLOR_RGB2BGR)

    def save(self, bgr: np.ndarray, out_path: str, jpeg_quality: int = 98) -> None:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        if self.alpha is not None and self.alpha.shape[:2] == rgb.shape[:2]:
            im = Image.fromarray(np.dstack([rgb, self.alpha]), "RGBA")
        else:
            im = Image.fromarray(rgb, "RGB")
        kw = {}
        if self.icc:
            kw["icc_profile"] = self.icc
        if self.exif and self.format in ("JPEG", "TIFF", "WEBP", "PNG"):
            kw["exif"] = self.exif
        tmp = out_path + ".tmp"
        if self.format == "JPEG":
            if im.mode != "RGB":
                im = im.convert("RGB")
            im.save(tmp, "JPEG", quality=jpeg_quality, subsampling=0, **kw)
        elif self.format == "PNG":
            im.save(tmp, "PNG", compress_level=6, **kw)
        elif self.format == "TIFF":
            im.save(tmp, "TIFF", compression="tiff_lzw", **kw)
        elif self.format == "WEBP":
            im.save(tmp, "WEBP", lossless=True, **kw)
        else:
            im.save(tmp, self.format, **kw)
        os.replace(tmp, out_path)


def copy_original(src: str, dst: str) -> None:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)
