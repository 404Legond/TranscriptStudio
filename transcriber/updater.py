"""Small, silent updater backed by the public GitHub Releases feed.

Updates are only installed after the release asset and its SHA-256 checksum
have both been downloaded and verified. Any network, parsing, or verification
failure leaves the currently installed app untouched.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from . import __version__, core

REPOSITORY = "404Legond/TranscriptStudio"
RELEASE_API = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
SETUP_ASSET = "TranscriptStudio-Setup.exe"
HASH_ASSET = SETUP_ASSET + ".sha256"
TIMEOUT = 4


def _version(value: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(value or ""))
    return tuple(int(n) for n in nums[:3]) or (0,)


def _json(url: str):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "TranscriptStudio"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read())


def _download(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "TranscriptStudio"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r, dest.open("wb") as out:
        while True:
            chunk = r.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _assets(release: dict) -> dict[str, str]:
    return {str(a.get("name")): str(a.get("browser_download_url")) for a in release.get("assets", []) if a.get("name") and a.get("browser_download_url")}


def auto_update() -> bool:
    """Install a newer release and return True when the app should exit.

    Development runs and non-Windows platforms are never modified. Failures
    are intentionally swallowed so an unavailable feed cannot block startup.
    """
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    try:
        release = _json(RELEASE_API)
        latest = str(release.get("tag_name") or release.get("name") or "")
        if _version(latest) <= _version(__version__):
            return False
        assets = _assets(release)
        if SETUP_ASSET not in assets or HASH_ASSET not in assets:
            return False
        root = core.data_dir() / "updates"
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as td:
            folder = Path(td)
            installer = folder / SETUP_ASSET
            checksum = folder / HASH_ASSET
            _download(assets[SETUP_ASSET], installer)
            _download(assets[HASH_ASSET], checksum)
            expected = re.search(r"\b[a-fA-F0-9]{64}\b", checksum.read_text(encoding="utf-8", errors="replace"))
            if not expected or _sha256(installer).lower() != expected.group(0).lower():
                return False
            target = Path(sys.executable).parent.resolve()
            subprocess.Popen([
                str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                "/CLOSEAPPLICATIONS", f"/DIR={target}",
            ], close_fds=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return True
    except Exception:
        return False
