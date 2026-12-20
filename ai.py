"""AI: find objects by name (YOLOX, Apache-2.0) and erase them (LaMa inpainting, Apache-2.0).

Runs on the graphics card through DirectML when available (any NVIDIA/AMD/Intel card on Windows),
otherwise on the processor.
"""
from __future__ import annotations

import os
import sys
import threading

import cv2
import numpy as np

COCO = ["person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
        "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog",
        "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella",
        "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball", "kite",
        "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket", "bottle",
        "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange",
        "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant",
        "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard", "cell phone",
        "microwave", "oven", "toaster", "sink", "refrigerator", "book", "clock", "vase", "scissors",
        "teddy bear", "hair drier", "toothbrush"]

# Friendly names people might type -> model class
ALIASES = {"people": "person", "persons": "person", "man": "person", "woman": "person", "kid": "person",
           "child": "person", "umbrellas": "umbrella", "parasol": "umbrella", "cars": "car",
           "bag": "handbag", "purse": "handbag", "phone": "cell phone", "table": "dining table",
           "sofa": "couch", "plant": "potted plant", "tv": "tv", "television": "tv", "chairs": "chair",
           "bottles": "bottle", "cups": "cup", "bike": "bicycle", "dog": "dog", "dogs": "dog",
           "cats": "cat", "birds": "bird", "trucks": "truck", "bench": "bench", "benches": "bench",
           "sign": "stop sign", "trash": "bottle"}


def resource_dir() -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "models")


def parse_targets(text: str) -> tuple[list[str], list[str]]:
    """'umbrellas, people' -> (['umbrella','person'], unknown words)."""
    found, unknown = [], []
    for raw in text.replace(";", ",").split(","):
        w = raw.strip().lower()
        if not w:
            continue
        name = w if w in COCO else ALIASES.get(w) or (w[:-1] if w.endswith("s") and w[:-1] in COCO else None)
        if name:
            if name not in found:
                found.append(name)
        else:
            unknown.append(raw.strip())
    return found, unknown


_lock = threading.Lock()
_sessions: dict[str, object] = {}
device_name = "processor"


def _session(fname: str):
    global device_name
    with _lock:
        if fname in _sessions:
            return _sessions[fname]
        path = os.path.join(resource_dir(), fname)
        if not os.path.exists(path):
            _sessions[fname] = None
            return None
        import onnxruntime as ort
        ort.set_default_logger_severity(3)
        avail = ort.get_available_providers()
        opts = ort.SessionOptions()
        sess = None
        if "DmlExecutionProvider" in avail:
            try:
                opts.enable_mem_pattern = False
                opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
                sess = ort.InferenceSession(path, opts, providers=["DmlExecutionProvider", "CPUExecutionProvider"])
                device_name = "graphics card"
            except Exception:
                sess = None
        if sess is None and "CUDAExecutionProvider" in avail:
            try:
                sess = ort.InferenceSession(path, providers=["CUDAExecutionProvider", "CPUExecutionProvider"])
                device_name = "graphics card"
            except Exception:
                sess = None
        if sess is None:
            sess = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
        _sessions[fname] = sess
        return sess


# ---------------------------------------------------------------- detection
def _yolox_decode(out: np.ndarray, size: int = 640) -> np.ndarray:
    grids, strides = [], []
    for s in (8, 16, 32):
        n = size // s
        xv, yv = np.meshgrid(np.arange(n), np.arange(n))
        grids.append(np.stack((xv, yv), 2).reshape(-1, 2))
        strides.append(np.full((n * n, 1), s))
    grids = np.concatenate(grids, 0)
    strides = np.concatenate(strides, 0)
    out = out.copy()
    out[:, :2] = (out[:, :2] + grids) * strides
    out[:, 2:4] = np.exp(out[:, 2:4]) * strides
    return out


def detect(bgr: np.ndarray, targets: list[str], conf: float = 0.35) -> list[tuple[int, int, int, int, float, str]]:
    """Return boxes (x1,y1,x2,y2,score,name) in full-image pixels."""
    sess = _session("yolox_m.onnx")
    if sess is None or not targets:
        return []
    h, w = bgr.shape[:2]
    r = min(640 / h, 640 / w)
    resized = cv2.resize(bgr, (int(w * r), int(h * r)), interpolation=cv2.INTER_AREA)
    pad = np.full((640, 640, 3), 114, np.uint8)
    pad[:resized.shape[0], :resized.shape[1]] = resized
    blob = pad.transpose(2, 0, 1)[None].astype(np.float32)
    out = sess.run(None, {sess.get_inputs()[0].name: blob})[0][0]
    if out[:, :2].max() < 100:  # raw grid outputs -> decode
        out = _yolox_decode(out)
    ids = [COCO.index(t) for t in targets]
    obj = out[:, 4]
    results = []
    for cid in ids:
        scores = obj * out[:, 5 + cid]
        keep = scores > conf
        if not keep.any():
            continue
        b = out[keep, :4]
        s = scores[keep]
        x1 = (b[:, 0] - b[:, 2] / 2) / r
        y1 = (b[:, 1] - b[:, 3] / 2) / r
        bw, bh = b[:, 2] / r, b[:, 3] / r
        boxes = np.stack([x1, y1, bw, bh], 1).tolist()
        idx = cv2.dnn.NMSBoxes(boxes, s.tolist(), conf, 0.45)
        for i in np.array(idx).reshape(-1):
            x, y, bw_, bh_ = boxes[int(i)]
            results.append((max(0, int(x)), max(0, int(y)), min(w, int(x + bw_)), min(h, int(y + bh_)),
                            float(s[int(i)]), COCO[cid]))
    return results


def mask_for_boxes(bgr: np.ndarray, boxes, max_area_frac: float = 0.25) -> np.ndarray:
    """Mask covering each detected object (whole box, slightly enlarged so no edges or shadow
    are left behind). Boxes bigger than max_area_frac of the photo are skipped (main subject)."""
    h, w = bgr.shape[:2]
    mask = np.zeros((h, w), np.uint8)
    for x1, y1, x2, y2, *_ in boxes:
        bw, bh = x2 - x1, y2 - y1
        if bw <= 2 or bh <= 2 or (bw * bh) / float(w * h) > max_area_frac:
            continue
        mx, my = int(bw * 0.06) + 3, int(bh * 0.06) + 3
        mask[max(0, y1 - my):min(h, y2 + my), max(0, x1 - mx):min(w, x2 + mx)] = 255
    return mask


# ---------------------------------------------------------------- erasing
def _lama(crop: np.ndarray, cmask: np.ndarray) -> np.ndarray | None:
    sess = _session("lama.onnx")
    if sess is None:
        return None
    ch, cw = crop.shape[:2]
    img = cv2.resize(crop, (512, 512), interpolation=cv2.INTER_AREA if max(ch, cw) > 512 else cv2.INTER_CUBIC)
    m = cv2.resize(cmask, (512, 512), interpolation=cv2.INTER_NEAREST)
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    inputs = sess.get_inputs()
    feed = {inputs[0].name: rgb.transpose(2, 0, 1)[None],
            inputs[1].name: (m > 127).astype(np.float32)[None, None]}
    out = sess.run(None, feed)[0][0].transpose(1, 2, 0)
    if out.max() <= 1.5:
        out = out * 255.0
    out = cv2.cvtColor(np.clip(out, 0, 255).astype(np.uint8), cv2.COLOR_RGB2BGR)
    return cv2.resize(out, (cw, ch), interpolation=cv2.INTER_CUBIC)


def erase(bgr: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Fill the masked areas. Only masked pixels change; everything else stays pixel-identical."""
    if not mask.any():
        return bgr
    h, w = bgr.shape[:2]
    result = bgr.copy()
    n, labels, stats, _ = cv2.connectedComponentsWithStats((mask > 127).astype(np.uint8), 8)
    # merge nearby regions into work areas
    regions = []
    for i in range(1, n):
        x, y, bw, bh, _a = stats[i]
        regions.append([x, y, x + bw, y + bh])
    merged = True
    while merged:
        merged = False
        for i in range(len(regions)):
            for j in range(i + 1, len(regions)):
                a, b = regions[i], regions[j]
                pad = 0.5 * max(a[2] - a[0], a[3] - a[1], b[2] - b[0], b[3] - b[1])
                if not (a[2] + pad < b[0] or b[2] + pad < a[0] or a[3] + pad < b[1] or b[3] + pad < a[1]):
                    regions[i] = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                    regions.pop(j)
                    merged = True
                    break
            if merged:
                break
    for x1, y1, x2, y2 in regions:
        bw, bh = x2 - x1, y2 - y1
        side = int(max(bw, bh) * 2.2) + 32           # include plenty of surrounding context
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        sx1, sy1 = max(0, cx - side // 2), max(0, cy - side // 2)
        sx2, sy2 = min(w, sx1 + side), min(h, sy1 + side)
        sx1, sy1 = max(0, sx2 - side), max(0, sy2 - side)
        crop = result[sy1:sy2, sx1:sx2]
        cmask = mask[sy1:sy2, sx1:sx2]
        filled = _lama(crop, cmask)
        if filled is None:  # model missing -> basic fill
            filled = cv2.inpaint(crop, (cmask > 127).astype(np.uint8), 7, cv2.INPAINT_TELEA)
        feather = max(3, int(0.02 * max(bw, bh))) | 1
        soft = cv2.GaussianBlur(cmask, (feather, feather), 0)
        soft = np.maximum(soft, cmask).astype(np.float32)[..., None] / 255.0
        result[sy1:sy2, sx1:sx2] = (filled * soft + crop * (1 - soft)).astype(np.uint8)
    return result


# ---------------------------------------------------------------- upright check
_face_lock = threading.Lock()
_face_det = None


def _faces_score(bgr: np.ndarray) -> float:
    """Sum of confident face scores in an image (faces are only found when upright)."""
    global _face_det
    path = os.path.join(resource_dir(), "yunet.onnx")
    if not os.path.exists(path):
        return 0.0
    h, w = bgr.shape[:2]
    with _face_lock:
        if _face_det is None:
            _face_det = cv2.FaceDetectorYN.create(path, "", (w, h), 0.75, 0.3, 50)
        _face_det.setInputSize((w, h))
        _n, faces = _face_det.detect(bgr)
    if faces is None:
        return 0.0
    return float(sum(f[-1] for f in faces if f[2] * f[3] > (0.012 * min(w, h)) ** 2))


def upright_turns(bgr: np.ndarray) -> int:
    """How many quarter-turns clockwise make the photo upright (0 = already upright).

    Only answers non-zero when faces clearly show the photo is sideways or upside down.
    """
    h, w = bgr.shape[:2]
    s = 640.0 / max(h, w)
    small = cv2.resize(bgr, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
    scores = []
    for k in range(4):  # k quarter-turns clockwise
        img = np.ascontiguousarray(np.rot90(small, -k)) if k else small
        scores.append(_faces_score(img))
    best = int(np.argmax(scores))
    if best == 0 or scores[best] < 0.85:
        return 0
    if scores[best] < 1.6 * max(scores[0], 0.3):
        return 0
    return best
