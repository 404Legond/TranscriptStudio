# Transcript Studio
Desktop app: pick YouTube, Ramsey or AP Classroom, paste a link, get a transcript to read, search, copy, save (TXT/MD/PDF/DOCX) and email.

- `transcriber/core.py` — URL parsing, YouTube captions (youtube-transcript-api) → fallback yt-dlp audio + local faster-whisper (`small`, downloaded on first use to `%LOCALAPPDATA%\TranscriptStudio\deps` with progress), optional OpenAI whisper-1 if `OPENAI_API_KEY` is set and the user ticks it; history; exports.
- `transcriber/server.py` — 127.0.0.1-only JSON API + UI, background jobs with progress.
- `transcriber/ui/index.html` — the UI (served into an Edge WebView2 window by pywebview).
- `transcriber/ramsey.py` — Ramsey: user signs into their own account in an app window and plays the lesson; audio is recorded only via `captureStream()` of media played without DRM. If the page uses EME/DRM or blocks capture, the app stops and says so. No system-audio/loopback recording, no access bypass.
- `transcriber/collegeboard.py` — AP Classroom: captions from the video's public Wistia embed JSON (`apd=` id) when present; otherwise the user signs into their own College Board account in an app window and plays the video. Audio is recorded only via `captureStream()` of media played without DRM. If the page uses EME/DRM or blocks capture, the app stops and says so. No system-audio/loopback recording, no access bypass.

Dev: `pip install -r requirements.txt && python run.py`. Tests: `python -m pytest -q` (`NET_TESTS=1` for real YouTube).
Windows build: `powershell -ExecutionPolicy Bypass -File build_windows.ps1`.

## Automatic updates
Packaged Windows builds check the public GitHub Releases feed on launch. A newer
installer is downloaded only after its SHA-256 sidecar matches; network or
verification failures leave the current version untouched. To publish a new
version, update `transcriber/__init__.py` and run
`powershell -ExecutionPolicy Bypass -File publish_update.ps1`.

## Packaging (Windows)
`build_windows.ps1` builds an onedir app from `TranscriptStudio.spec`. On first launch the app
downloads ffmpeg 9.0.2 (gyan.dev essentials), deno 2.9.7 and faster-whisper
small (rev 536b066), about 640 MB, into `%LOCALAPPDATA%\TranscriptStudio\deps` (history lives in `history\` under the same root). Every file is
checked against a SHA256 pinned in `transcriber/deps.py` and is never installed on a mismatch.
