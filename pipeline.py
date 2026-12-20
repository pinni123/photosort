"""Batch job: grade, straighten, remove objects, save. Session is saved so work can be resumed."""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field


import numpy as np

from . import ai, grading, imageio, straighten


@dataclass
class Settings:
    straighten: bool = True
    auto_rotate: bool = True
    max_fix_deg: float = 10.0
    remove: bool = False
    remove_targets: list[str] = field(default_factory=list)
    max_object_frac: float = 0.25
    strictness: int = 3
    jpeg_quality: int = 98


@dataclass
class Item:
    src: str
    rel: str
    out: str = ""            # edited copy (empty = not processed yet)
    status: str = ""         # current color (user can change)
    auto_status: str = ""    # what the app decided
    reasons: list[str] = field(default_factory=list)
    edits: list[str] = field(default_factory=list)
    error: str = ""


class Session:
    def __init__(self, input_dir: str, work_dir: str, settings: Settings):
        self.input_dir = input_dir
        self.work_dir = work_dir
        self.settings = settings
        self.items: list[Item] = []
        self.created = time.time()
        self.exported = ""   # where/when last saved, shown in the job list

    @property
    def name(self) -> str:
        return os.path.basename(self.input_dir.rstrip("/\\")) or self.input_dir

    # ---------- persistence
    @property
    def state_path(self) -> str:
        return os.path.join(self.work_dir, "session.json")

    def save(self) -> None:
        os.makedirs(self.work_dir, exist_ok=True)
        data = {"input_dir": self.input_dir, "settings": asdict(self.settings),
                "created": self.created, "exported": self.exported,
                "items": [asdict(i) for i in self.items]}
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, self.state_path)

    @classmethod
    def load(cls, work_dir: str) -> "Session":
        with open(os.path.join(work_dir, "session.json"), encoding="utf-8") as f:
            data = json.load(f)
        known = Settings.__dataclass_fields__
        s = cls(data["input_dir"], work_dir, Settings(**{k: v for k, v in data["settings"].items() if k in known}))
        s.created = data.get("created", os.path.getmtime(os.path.join(work_dir, "session.json")))
        s.exported = data.get("exported", "")
        s.items = [Item(**i) for i in data["items"]]
        return s

    def scan(self) -> None:
        self.items = [Item(src=p, rel=os.path.relpath(p, self.input_dir))
                      for p in imageio.list_images(self.input_dir)]

    def counts(self) -> dict:
        c = {grading.GREEN: 0, grading.YELLOW: 0, grading.RED: 0, "": 0}
        for i in self.items:
            c[i.status] = c.get(i.status, 0) + 1
        return c

    # ---------- processing
    def process(self, item: Item, force_edit: bool = False) -> None:
        """Grade one photo and (unless it is red) make the edited copy."""
        st = self.settings
        try:
            photo = imageio.Photo(item.src)
            turns = ai.upright_turns(photo.bgr) if st.auto_rotate else 0
            if turns:
                photo.bgr = np.ascontiguousarray(np.rot90(photo.bgr, -turns))
                if photo.alpha is not None:
                    photo.alpha = np.ascontiguousarray(np.rot90(photo.alpha, -turns))
            tilt, conf = straighten.detect_tilt(photo.bgr) if st.straighten else (None, 0.0)
            g = grading.analyze(photo.bgr, tilt, st.strictness, st.max_fix_deg, conf)
            if not item.auto_status:
                item.auto_status = g.status
                item.status = g.status
                item.reasons = g.reasons
            if item.status == grading.RED and not force_edit:
                return
            self._edit(item, photo, tilt, turns)
        except Exception as e:  # unreadable file etc.
            item.error = str(e)
            if not item.status:
                item.status = item.auto_status = grading.RED
                item.reasons = ["Could not open this file"]

    def _edit(self, item: Item, photo: imageio.Photo, tilt, turns: int = 0) -> None:
        st = self.settings
        bgr, alpha = photo.bgr, photo.alpha
        edits = []
        if turns:
            edits.append("Turned upright")
        elif photo.orientation != 1:
            edits.append("Turned upright")  # camera's sideways flag baked in so every TV/viewer shows it right
        if st.straighten and tilt is not None and 0.5 <= abs(tilt) <= st.max_fix_deg:
            bgr, alpha = straighten.rotate_and_crop(bgr, tilt, alpha)
            edits.append(f"Straightened {tilt:+.1f} degrees")
        if st.remove and st.remove_targets:
            boxes = ai.detect(bgr, st.remove_targets)
            mask = ai.mask_for_boxes(bgr, boxes, st.max_object_frac)
            if mask.any():
                bgr = ai.erase(bgr, mask)
                names = sorted({b[5] for b in boxes})
                edits.append("Removed " + ", ".join(names))
        out = os.path.join(self.work_dir, "edited", item.rel)
        if edits:
            photo.alpha = alpha
            photo.save(bgr, out, st.jpeg_quality)
        else:
            imageio.copy_original(item.src, out)  # untouched = exact original
        item.out = out
        item.edits = edits

    def save_manual(self, item: Item, photo: imageio.Photo, bgr, alpha, note: str) -> None:
        """Save a photo edited by hand in the editor."""
        out = os.path.join(self.work_dir, "edited", item.rel)
        photo.alpha = alpha
        photo.save(bgr, out, self.settings.jpeg_quality)
        item.out = out
        if note not in item.edits:
            item.edits = [e for e in item.edits if e != "Edited by hand"] + [note]
        self.save()

    def display_path(self, item: Item) -> str:
        return item.out if item.out and os.path.exists(item.out) else item.src
