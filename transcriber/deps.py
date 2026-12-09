"""First-run dependencies: ffmpeg, deno and the faster-whisper model.
(yt-dlp itself is the bundled Python module, so no yt-dlp.exe is downloaded.)

Everything lands in deps_root()\\deps, where deps_root() is the app data root
(%LOCALAPPDATA%\\TranscriptStudio on Windows, shared with history\\). Each file is
downloaded to <name>.part (resumed with an HTTP Range request when possible), checked
against a pinned SHA256 and only then renamed into place. A hash mismatch deletes the
partial file and raises HashMismatch: we never install or run an unverified file.

Hashes below were computed on the box on 2026-10-16 from the official release downloads
and cross-checked against the publisher's own checksum (deno
.sha256sum, GitHub asset digests, Hugging Face LFS sha256). Never edit one by hand.
"""
from __future__ import annotations
import hashlib, os, shutil, sys, threading, time, urllib.error, urllib.request, zipfile
from dataclasses import dataclass, field
from pathlib import Path

APP_DIR_NAME = "TranscriptStudio"
CHUNK = 1 << 16


@dataclass(frozen=True)
class File:
    url: str
    sha256: str           # lowercase hex; "TODO" means unverified and refuses to install
    size: int
    dest: str             # path under the dep dir for the downloaded file
    extract: dict = field(default_factory=dict)   # zip member -> path under dep dir


@dataclass(frozen=True)
class Dep:
    name: str
    version: str
    files: tuple
    exe: str              # path under the dep dir that proves it's installed (tool or model.bin)
    label: str = ""


_HF = "https://huggingface.co/Systran/faster-whisper-small/resolve/536b0662742c02347bc0e980a01041f333bce120/"

# Windows x64 pins. Upgrading = change url+sha256+size+version together, from the official release.
MANIFEST: tuple = (
    Dep("ffmpeg", "9.0.2", (File(
        "https://github.com/GyanD/codexffmpeg/releases/download/9.0.2/ffmpeg-9.0.2-essentials_build.zip",
        "60f467265b1e312373dbcd92200c2618a74850f98d3d078e94296bb3fa2047ba", 114768076, "ffmpeg.zip",
        {"ffmpeg-9.0.2-essentials_build/bin/ffmpeg.exe": "ffmpeg.exe",
         "ffmpeg-9.0.2-essentials_build/bin/ffprobe.exe": "ffprobe.exe"}),), "ffmpeg.exe", "ffmpeg"),
    Dep("deno", "2.9.7", (File(
        "https://github.com/denoland/deno/releases/download/v2.9.7/deno-x86_64-pc-windows-msvc.zip",
        "a0c3101b4158d1dfb7d6a78a7bf0f3de80c96bb423c152beec8beb22786f2238", 42630221, "deno.zip",
        {"deno.exe": "deno.exe"}),), "deno.exe", "JavaScript runtime (deno)"),
    Dep("whisper-small", "536b066", (
        File(_HF + "config.json", "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828", 2370, "config.json"),
        File(_HF + "tokenizer.json", "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab", 2203239, "tokenizer.json"),
        File(_HF + "vocabulary.txt", "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913", 459861, "vocabulary.txt"),
        File(_HF + "model.bin", "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671", 483546902, "model.bin"),
    ), "model.bin", "speech model (faster-whisper small)"),
)


class HashMismatch(Exception):
    pass


class DepError(Exception):
    pass


def deps_root() -> Path:
    """The single app data root (same as core.data_dir()); TRANSCRIPTAPP_DEPS overrides it for tests."""
    base = os.environ.get("TRANSCRIPTAPP_DEPS")
    if base:
        return Path(base)
    from .core import data_dir
    return data_dir()


def dep_dir(dep: Dep, root: Path | None = None) -> Path:
    return (root or deps_root()) / "deps" / dep.name / dep.version


def get(name: str, manifest=None) -> Dep:
    for d in manifest or MANIFEST:
        if d.name == name:
            return d
    raise KeyError(name)


def _marker(dep, root):
    return dep_dir(dep, root) / ".verified"


def installed(dep: Dep, root: Path | None = None) -> bool:
    """Installed = the verified marker exists and the key file is present."""
    d = dep_dir(dep, root)
    return _marker(dep, root).exists() and (d / dep.exe).exists()


def tool_path(name: str, root: Path | None = None, manifest=None) -> Path | None:
    dep = get(name, manifest)
    return dep_dir(dep, root) / dep.exe if installed(dep, root) else None


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def download(f: File, dest: Path, on_bytes=lambda n: None, retries=3, timeout=30, backoff=1.0) -> Path:
    """Download f.url to dest via dest.part with resume and retry; verify SHA256; atomic rename.

    on_bytes(n) is called with the running byte count (including resumed bytes)."""
    if not f.sha256 or f.sha256.upper().startswith("TODO"):
        raise DepError(f"No verified hash pinned for {f.url}; refusing to download.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    last = None
    for attempt in range(retries + 1):
        try:
            have = part.stat().st_size if part.exists() else 0
            if f.size and have > f.size:
                part.unlink(); have = 0
            if not (f.size and have == f.size):
                req = urllib.request.Request(f.url, headers={"User-Agent": "TranscriptStudio/1"})
                if have:
                    req.add_header("Range", f"bytes={have}-")
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    if have and r.status != 206:      # server ignored Range: start over
                        have = 0
                    with open(part, "ab" if have else "wb") as out:
                        on_bytes(have)
                        while True:
                            b = r.read(CHUNK)
                            if not b:
                                break
                            out.write(b); have += len(b); on_bytes(have)
                if f.size and have < f.size:
                    raise DepError(f"Connection closed early ({have}/{f.size} bytes)")
            got = sha256_file(part)
            if got != f.sha256.lower():
                part.unlink(missing_ok=True)
                raise HashMismatch(f"SHA256 mismatch for {f.url}: expected {f.sha256}, got {got}")
            os.replace(part, dest)
            return dest
        except HashMismatch:
            raise                                   # fail closed, no retry with the same bytes
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 416:                       # bad range: discard partial
                part.unlink(missing_ok=True)
            elif 400 <= e.code < 500 and e.code not in (408, 429):
                break
        except (OSError, DepError) as e:
            last = e
        if attempt < retries:
            time.sleep(backoff * (2 ** attempt))
    raise DepError(f"Download failed for {f.url}: {last}")


def _extract(zpath: Path, members: dict, d: Path):
    with zipfile.ZipFile(zpath) as z:
        for member, target in members.items():
            out = d / target
            tmp = out.with_name(out.name + ".tmp")
            with z.open(member) as src, open(tmp, "wb") as dst:
                shutil.copyfileobj(src, dst)
            os.replace(tmp, out)


def install(dep: Dep, root: Path | None = None, progress=lambda stage, pct, msg: None, **kw) -> Path:
    d = dep_dir(dep, root)
    if installed(dep, root):
        progress(dep.name, 100, f"{dep.label or dep.name} ready")
        return d / dep.exe
    total = sum(f.size for f in dep.files) or 1
    base = 0
    for f in dep.files:
        def ob(n, base=base):
            done = base + n
            progress(dep.name, min(100.0, done / total * 100),
                     f"Downloading {dep.label or dep.name} ({done >> 20} / {total >> 20} MB)")
        target = d / f.dest
        if not (target.exists() and not f.extract):   # finished non-archive files are kept between runs
            download(f, target, ob, **kw)
        if f.extract:
            _extract(target, f.extract, d)
            target.unlink(missing_ok=True)
        base += f.size
    _marker(dep, root).write_text(dep.version)
    progress(dep.name, 100, f"{dep.label or dep.name} ready")
    return d / dep.exe


def status(root: Path | None = None, manifest=None) -> dict:
    manifest = manifest or MANIFEST
    return {d.name: {"installed": installed(d, root), "version": d.version, "label": d.label or d.name,
                     "bytes": sum(f.size for f in d.files)} for d in manifest}


# ---- background job for the UI ----
STATE = {"state": "idle", "dep": None, "pct": None, "msg": "", "error": None,
         "total_bytes": 0, "done_bytes": 0, "bps": None, "eta_s": None}
_lock = threading.Lock()
CANCEL = threading.Event()


class Cancelled(Exception):
    pass


def cancel_install() -> dict:
    """Ask the running install to stop at its next progress tick. Partial downloads are kept for resume."""
    if STATE["state"] == "running":
        CANCEL.set()
    return dict(STATE)


def start_install(root: Path | None = None, manifest=None, **kw) -> dict:
    manifest = manifest or MANIFEST
    """Install every missing dep in a background thread; progress lives in STATE."""
    with _lock:
        if STATE["state"] == "running":
            return dict(STATE)
        todo = [d for d in manifest if not installed(d, root)]
        total = sum(f.size for d in todo for f in d.files)
        CANCEL.clear()
        STATE.update(state="running", dep=None, pct=0, msg="Preparing", error=None,
                     total_bytes=total, done_bytes=0, bps=None, eta_s=None)

    def run():
        base, t0, b0 = 0, None, 0
        try:
            for dep in todo:
                dep_total = sum(f.size for f in dep.files)

                def prog(s, p, m, base=base, dep_total=dep_total):
                    nonlocal t0, b0
                    if CANCEL.is_set():
                        raise Cancelled()
                    done = base + int((p or 0) / 100 * dep_total)
                    now = time.monotonic()
                    if t0 is None:          # first sample (may include resumed bytes): start the clock here
                        t0, b0 = now, done
                    el = now - t0
                    bps = (done - b0) / el if el >= 2 and done > b0 else None
                    STATE.update(dep=s, msg=m, done_bytes=done, pct=done / total * 100 if total else 100,
                                 bps=bps, eta_s=(total - done) / bps if bps else None)
                install(dep, root, prog, **kw)
                base += dep_total
            STATE.update(state="done", pct=100, eta_s=0, msg="All components ready")
        except Cancelled:
            STATE.update(state="cancelled", msg="Setup cancelled", eta_s=None, bps=None)
        except HashMismatch as e:
            STATE.update(state="error", error=f"Integrity check failed, nothing was installed: {e}")
        except Exception as e:
            STATE.update(state="error", error=str(e) or type(e).__name__)
    threading.Thread(target=run, daemon=True).start()
    return dict(STATE)
