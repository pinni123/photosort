"""USB drive detection, renaming and the 'if found' contact file (Windows)."""
from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass

MAX_SIZE_BYTES = 34_400_000_000  # "32 GB" sticks; covers marketing vs. real size


@dataclass
class Drive:
    root: str      # e.g. "E:\\"
    label: str
    total: int
    free: int

    @property
    def title(self) -> str:
        return f"{self.label or 'USB DRIVE'} ({self.root.rstrip(os.sep)})  {self.total / 1e9:.0f} GB"


def _label(root: str) -> str:
    if sys.platform != "win32":
        return os.path.basename(root.rstrip("/"))
    import ctypes
    buf = ctypes.create_unicode_buffer(261)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(ctypes.c_wchar_p(root), buf, 261, None, None, None, None, 0)
    return buf.value if ok else ""


def _removable_roots() -> list[str]:
    if sys.platform == "win32":
        import ctypes
        roots = []
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for i in range(26):
            if mask & (1 << i):
                root = f"{chr(65 + i)}:\\"
                if ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)) == 2:  # DRIVE_REMOVABLE
                    roots.append(root)
        return roots
    # testing on other systems: PHOTOSORT_FAKE_USB=/path/to/folder
    fake = os.environ.get("PHOTOSORT_FAKE_USB")
    return [fake] if fake and os.path.isdir(fake) else []


def small_usb_drives() -> list[Drive]:
    out = []
    for root in _removable_roots():
        try:
            du = shutil.disk_usage(root)
        except OSError:
            continue  # card reader with no card, etc.
        if du.total <= MAX_SIZE_BYTES or os.environ.get("PHOTOSORT_FAKE_USB"):
            out.append(Drive(root, _label(root), du.total, du.free))
    return out


def clean_label(text: str) -> str:
    """USB names: up to 11 characters, no special symbols."""
    bad = '*?/\\|.,;:+=[]<>"'
    return "".join(c for c in text.upper() if c not in bad)[:11].strip()


def rename(drive: Drive, new_label: str) -> bool:
    new_label = clean_label(new_label)
    if sys.platform != "win32":
        return True
    import ctypes
    return bool(ctypes.windll.kernel32.SetVolumeLabelW(ctypes.c_wchar_p(drive.root), ctypes.c_wchar_p(new_label)))


CONTACT_FILE = "IF FOUND - CONTACT INFO.txt"


def contact_text(photographer: dict, customer: dict) -> str:
    def block(d):
        rows = [f"  {k}: {v}" for k, v in d.items() if str(v).strip()]
        return "\n".join(rows) if rows else "  (not given)"
    return ("IF FOUND, PLEASE CONTACT\r\n"
            "========================\r\n\r\n"
            "PHOTOGRAPHER\r\n" + block(photographer).replace("\n", "\r\n") + "\r\n\r\n"
            "CUSTOMER\r\n" + block(customer).replace("\n", "\r\n") + "\r\n")


def eject(drive: Drive) -> None:
    """Best effort 'safely remove' so the user can unplug."""
    if sys.platform != "win32":
        return
    try:
        import subprocess
        letter = drive.root[0]
        ps = f"(New-Object -comObject Shell.Application).Namespace(17).ParseName('{letter}:').InvokeVerb('Eject')"
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], timeout=15,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        pass
