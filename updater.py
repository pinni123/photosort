"""Checks GitHub for a newer version."""
from __future__ import annotations

import json
import urllib.request

from .version import GITHUB_REPO, VERSION


def _tuple(v: str) -> tuple:
    return tuple(int(x) for x in v.lstrip("vV").split(".") if x.isdigit())


def check() -> tuple[str, str] | None:
    """Return (new_version, download_url) if an update exists, else None."""
    if not GITHUB_REPO or "/" not in GITHUB_REPO:
        return None
    url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "PhotoSort"})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.load(r)
    tag = data.get("tag_name", "")
    if tag and _tuple(tag) > _tuple(VERSION):
        for a in data.get("assets", []):
            if a.get("name", "").lower().endswith(".exe"):
                return tag, a["browser_download_url"]
        return tag, data.get("html_url", "")
    return None


def download(url: str, dest: str, progress=None) -> str:
    """Download the new installer. progress(done_bytes, total_bytes) is called along the way."""
    req = urllib.request.Request(url, headers={"User-Agent": "PhotoSort"})
    with urllib.request.urlopen(req, timeout=30) as r, open(dest + ".part", "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    import os
    os.replace(dest + ".part", dest)
    return dest


def run_installer(path: str) -> None:
    """Start the installer quietly; it closes PhotoSort, installs, and reopens it."""
    import subprocess
    subprocess.Popen([path, "/SILENT", "/SUPPRESSMSGBOXES", "/CLOSEAPPLICATIONS", "/NORESTART"],
                     close_fds=True)
