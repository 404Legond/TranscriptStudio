# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Transcript Studio (Windows x64). Build with build_windows.ps1.
#
# ONEDIR, not onefile: onefile re-extracts the whole bundle (ctranslate2 + Python, ~150+ MB)
# into %TEMP% on every launch, which makes startup slow, leaves stale _MEI folders when the
# app is killed, and is the layout antivirus tools flag most. Onedir starts instantly and is
# shipped as a portable zip (an installer can wrap the same folder later).
#
# NOT bundled on purpose: ffmpeg, deno and the whisper model. transcriber/deps.py
# downloads them on first run into %LOCALAPPDATA%\TranscriptStudio\deps with pinned SHA256 checks.
from PyInstaller.utils.hooks import collect_all, collect_data_files

datas = [("transcriber/ui", "transcriber/ui")]
binaries, hiddenimports = [], ["transcriber.deps"]
for pkg in ("faster_whisper", "ctranslate2", "yt_dlp", "yt_dlp_ejs", "webview", "youtube_transcript_api"):
    d, b, h = collect_all(pkg)
    datas += d; binaries += b; hiddenimports += h
datas += collect_data_files("fpdf")      # fonts used by PDF export
datas += collect_data_files("docx")      # python-docx default template

a = Analysis(
    ["run.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["imageio_ffmpeg", "deno", "tkinter", "matplotlib", "torch", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="TranscriptStudio",
          icon="transcriber/logo.ico", console=False, upx=False, disable_windowed_traceback=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="TranscriptStudio")
