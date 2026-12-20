"""Batch job: grade, straighten, remove objects, save. Session is saved so work can be resumed."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field


from . import ai, grading, imageio, straighten


@dataclass
class Settings:
    straighten: bool = True
    max_fix_deg: float = 10.0
    remove: bool = False
    remove_targets: list[str] = field(default_factory=list)
    max_object_frac: float = 0.25
    strictness: int = 3
    jpeg_quality: int = 95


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

    # ---------- persistence
    @property
    def state_path(self) -> str:
        return os.path.join(self.work_dir, "session.json")

    def save(self) -> None:
        os.makedirs(self.work_dir, exist_ok=True)
        data = {"input_dir": self.input_dir, "settings": asdict(self.settings),
                "items": [asdict(i) for i in self.items]}
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, self.state_path)

    @classmethod
    def load(cls, work_dir: str) -> "Session":
        with open(os.path.join(work_dir, "session.json"), encoding="utf-8") as f:
            data = json.load(f)
        s = cls(data["input_dir"], work_dir, Settings(**data["settings"]))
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
            tilt, conf = straighten.detect_tilt(photo.bgr) if st.straighten else (None, 0.0)
            g = grading.analyze(photo.bgr, tilt, st.strictness, st.max_fix_deg, conf)
            if not item.auto_status:
                item.auto_status = g.status
                item.status = g.status
                item.reasons = g.reasons
            if item.status == grading.RED and not force_edit:
                return
            self._edit(item, photo, tilt)
        except Exception as e:  # unreadable file etc.
            item.error = str(e)
            if not item.status:
                item.status = item.auto_status = grading.RED
                item.reasons = ["Could not open this file"]

    def _edit(self, item: Item, photo: imageio.Photo, tilt) -> None:
        st = self.settings
        bgr, alpha = photo.bgr, photo.alpha
        edits = []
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

    def display_path(self, item: Item) -> str:
        return item.out if item.out and os.path.exists(item.out) else item.src
