"""Core: URL parsing, YouTube captions/audio, local + OpenAI transcription, history, exports."""
from __future__ import annotations
import json, os, re, shutil, subprocess, sys, tempfile, threading, time, uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path
from urllib.parse import urlparse, parse_qs

APP_NAME = "Transcript Studio"


def data_dir() -> Path:
    base = os.environ.get("TRANSCRIBER_HOME")
    if base:
        p = Path(base)
    elif sys.platform == "win32":
        p = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "TranscriptStudio"
    else:
        p = Path.home() / ".transcript-studio"
    p.mkdir(parents=True, exist_ok=True)
    return p


@dataclass
class Segment:
    start: float
    end: float
    text: str


@dataclass
class Transcript:
    id: str
    source: str            # "youtube" | "ramsey" | "collegeboard"
    url: str
    title: str
    method: str            # "captions" | "auto_captions" | "whisper"
    language: str
    created: float
    segments: list[Segment] = field(default_factory=list)
    note: str = ""
    engine: str | None = None  # whisper only: model name, "small" (local) or "whisper-1" (OpenAI); None/"" = absent

    def to_dict(self):
        return asdict(self)

    @staticmethod
    def from_dict(d):
        d = dict(d)
        d["segments"] = [Segment(**s) for s in d.get("segments", [])]
        return Transcript(**d)


SOURCES = ("youtube", "ramsey", "collegeboard")
METHODS = ("captions", "auto_captions", "whisper")


def method_kind(method: str) -> str:
    """Normalise `method` to captions|auto_captions|whisper|unknown (docs/transcript-spec.md).
    Also maps the legacy d484311 strings ("captions (auto-generated)", "local whisper (...)", "openai ...")."""
    m = (method or "").strip().lower()
    if m in METHODS:
        return m
    if m.startswith("captions"):
        return "auto_captions" if ("auto" in m or "generated" in m) else "captions"
    if "whisper" in m or m.startswith("openai"):
        return "whisper"
    return "unknown"


def api_view(d: dict) -> dict:
    """Stored fields plus normalised `source_kind`, `method_kind` and ISO-8601 UTC `created_at`."""
    import datetime as _dt
    out = dict(d)
    out["source_kind"] = d.get("source") if d.get("source") in SOURCES else "unknown"
    out["method_kind"] = method_kind(d.get("method", ""))
    eng = d.get("engine")
    out["engine"] = eng.strip() if isinstance(eng, str) and eng.strip() else None   # None or "" = absent
    try:
        out["created_at"] = _dt.datetime.fromtimestamp(float(d.get("created", 0)), _dt.timezone.utc).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError):
        out["created_at"] = None
    return out


# ---------- URL parsing ----------
_YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def youtube_id(url: str) -> str | None:
    url = (url or "").strip()
    if _YT_ID.match(url):
        return url
    try:
        u = urlparse(url if "://" in url else "https://" + url)
    except ValueError:
        return None
    host = (u.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    cand = None
    if host == "youtu.be":
        cand = u.path.strip("/").split("/")[0]
    elif host in ("youtube.com", "music.youtube.com", "youtube-nocookie.com"):
        if u.path == "/watch":
            cand = parse_qs(u.query).get("v", [None])[0]
        else:
            parts = u.path.strip("/").split("/")
            if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v"):
                cand = parts[1]
    return cand if cand and _YT_ID.match(cand) else None


RAMSEY_HOSTS = ("ramseysolutions.com", "ramseyplus.com", "financialpeace.com", "ramseyclassroom.com")

# AP Classroom only (not every collegeboard.org property). Subdomains of this host are fine.
COLLEGEBOARD_HOSTS = ("apclassroom.collegeboard.org",)


def is_ramsey_url(url: str) -> bool:
    """http(s) link on a Ramsey host or any subdomain of one. Hash fragments (#/enrollment/...) are fine."""
    try:
        u = urlparse((url or "").strip())
        host = (u.hostname or "").lower()
    except ValueError:
        return False
    if u.scheme not in ("http", "https") or u.username or u.password:
        return False
    return any(host == h or host.endswith("." + h) for h in RAMSEY_HOSTS)


def is_collegeboard_url(url: str) -> bool:
    """http(s) link on apclassroom.collegeboard.org or a subdomain. Query (apd, unit) and hash are kept."""
    try:
        u = urlparse((url or "").strip())
        host = (u.hostname or "").lower()
    except ValueError:
        return False
    if u.scheme not in ("http", "https") or u.username or u.password:
        return False
    return any(host == h or host.endswith("." + h) for h in COLLEGEBOARD_HOSTS)


# ---------- tools ----------
def ffmpeg_exe() -> str:
    from . import deps
    p = deps.tool_path("ffmpeg")
    if p:
        return str(p)
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg") or "ffmpeg"


Progress = callable  # progress(stage:str, pct:float|None, msg:str)


def _noop(*a, **k):
    pass


def ytdlp_base_opts() -> dict:
    """Options every YoutubeDL gets: point yt-dlp at the verified deno from deps when present."""
    from . import deps
    d = deps.tool_path("deno")
    return {"js_runtimes": {"deno": {"path": str(d)}}} if d else {}


# ---------- YouTube ----------
class YouTubeUnavailable(RuntimeError):
    """A video we must not or cannot fetch (private, members-only, age-gated, removed...).
    The message is shown to the user as is; we never try to work around it."""


_BLOCKED = [
    (("private video",), "This video is private, so there's no transcript to get."),
    (("members-only", "join this channel"), "This video is for channel members only, so it can't be transcribed here."),
    (("sign in to confirm your age", "age-restricted", "inappropriate for some users"),
     "This video is age-restricted. YouTube requires sign-in for it, so it can't be transcribed here."),
    (("video unavailable", "has been removed", "no longer available", "terminated"),
     "This video isn't available (it may have been removed or blocked in your region)."),
    (("premieres in", "live event will begin", "is_upcoming"), "This video hasn't started yet, so there's nothing to transcribe."),
    (("sign in to confirm you", "not a bot"), "YouTube is asking for a sign-in check from this network right now. Try again later."),
]


def friendly_youtube_error(exc: BaseException) -> str | None:
    msg = str(exc).lower()
    for keys, text in _BLOCKED:
        if any(k in msg for k in keys):
            return text
    return None


_TAG = re.compile(r"<[^>]+>")
_NOISE = re.compile(r"^\s*[\[(](music|applause|laughter|silence|inaudible)[\])]\s*$", re.I)


def clean_caption(text: str) -> str:
    import html
    t = html.unescape(_TAG.sub("", text or "")).replace("\n", " ")
    t = re.sub(r"\s+", " ", t).strip()
    return "" if _NOISE.match(t) else t


def dedupe_rolling(segs: list[Segment]) -> list[Segment]:
    """Auto-captions often repeat the previous line as the start of the next one. Drop the
    repeated prefix so the reader doesn't show every phrase twice. Never reorders or invents text."""
    out: list[Segment] = []
    for s in segs:
        if out:
            prev = out[-1].text
            if s.text == prev:
                out[-1].end = max(out[-1].end, s.end); continue
            if s.text.startswith(prev + " "):
                s = Segment(s.start, s.end, s.text[len(prev):].strip())
        if s.text:
            out.append(s)
    return out


def _pick_lang(avail: list[str], langs) -> str | None:
    for l in langs:
        if l in avail:
            return l
    for l in avail:
        if l.split("-")[0] == "en":
            return l
    return avail[0] if avail else None


def youtube_captions(video_id: str, langs=("en", "en-US", "en-GB")) -> tuple[list[Segment], str] | None:
    """Human captions first, then auto-generated, via youtube-transcript-api. Returns None when
    the API has nothing (or is blocked), so the caller can try yt-dlp subtitles."""
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        tl = YouTubeTranscriptApi().list(video_id)
    except Exception:
        return None
    chosen = None
    for finder in (tl.find_manually_created_transcript, tl.find_generated_transcript):
        try:
            chosen = finder(list(langs)); break
        except Exception:
            pass
    if chosen is None:
        chosen = next(iter(tl), None)
        if chosen is None:
            return None
    try:
        fetched = chosen.fetch()
    except Exception:
        return None
    segs = [Segment(s.start, s.start + s.duration, clean_caption(s.text)) for s in fetched.snippets]
    segs = [x for x in segs if x.text]
    if chosen.is_generated:
        segs = dedupe_rolling(segs)
    kind = "captions (auto-generated)" if chosen.is_generated else "captions"
    return (segs, f"{kind}|{chosen.language_code}") if segs else None


def parse_json3(data: dict) -> list[Segment]:
    segs = []
    for ev in data.get("events", []):
        if "segs" not in ev:
            continue
        txt = clean_caption("".join(x.get("utf8", "") for x in ev["segs"]))
        if txt:
            st = ev.get("tStartMs", 0) / 1000.0
            segs.append(Segment(st, st + ev.get("dDurationMs", 0) / 1000.0, txt))
    return segs


def youtube_info(url: str) -> dict:
    """Metadata only. Raises YouTubeUnavailable for private / members-only / age-gated videos."""
    import yt_dlp
    try:
        with yt_dlp.YoutubeDL({**ytdlp_base_opts(), "quiet": True, "no_warnings": True, "skip_download": True,
                               "noprogress": True, "noplaylist": True}) as y:
            info = y.extract_info(url, download=False)
    except Exception as e:
        f = friendly_youtube_error(e)
        if f:
            raise YouTubeUnavailable(f) from None
        raise
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise YouTubeUnavailable("This is a live or upcoming stream. Try again after it has finished.")
    if info.get("availability") in ("private", "premium_only", "subscriber_only", "needs_auth"):
        raise YouTubeUnavailable(friendly_youtube_error(Exception(info["availability"].replace("_", " ")))
                                 or "This video needs a sign-in, so it can't be transcribed here.")
    return info


def ytdlp_captions(info: dict, langs=("en", "en-US", "en-GB")) -> tuple[list[Segment], str] | None:
    """Fallback: the json3 subtitle track yt-dlp lists for the video (human first, then auto)."""
    import urllib.request
    for key, kind in (("subtitles", "captions"), ("automatic_captions", "captions (auto-generated)")):
        tracks = {k: v for k, v in (info.get(key) or {}).items() if k != "live_chat"}
        lang = _pick_lang(list(tracks), langs)
        if not lang:
            continue
        fmt = next((t for t in tracks[lang] if t.get("ext") == "json3"), None)
        if not fmt or not fmt.get("url"):
            continue
        try:
            with urllib.request.urlopen(fmt["url"], timeout=30) as r:
                segs = parse_json3(json.loads(r.read()))
        except Exception:
            continue
        if kind != "captions":
            segs = dedupe_rolling(segs)
        if segs:
            return segs, f"{kind}|{lang}"
    return None


def youtube_title(url: str) -> str:
    try:
        return youtube_info(url).get("title") or url
    except Exception:
        return url


def youtube_audio(url: str, out_dir: Path, progress=_noop) -> Path:
    import yt_dlp

    def hook(d):
        if d.get("status") == "downloading":
            tot = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if tot:
                progress("download", d.get("downloaded_bytes", 0) / tot * 100, "Downloading audio")
    opts = {**ytdlp_base_opts(), "format": "bestaudio/best", "outtmpl": str(out_dir / "audio.%(ext)s"), "quiet": True,
            "no_warnings": True, "noplaylist": True, "noprogress": True, "progress_hooks": [hook],
            "ffmpeg_location": ffmpeg_exe()}
    try:
        with yt_dlp.YoutubeDL(opts) as y:
            info = y.extract_info(url, download=True)
            return Path(y.prepare_filename(info))
    except Exception as e:
        f = friendly_youtube_error(e)
        if f:
            raise YouTubeUnavailable(f) from None
        raise


# ---------- transcription ----------
MODEL_NAME = os.environ.get("TRANSCRIBER_MODEL", "small")
_model_lock = threading.Lock()
_model = None


def model_dir() -> Path:
    """HF cache for non-pinned models; lives under deps\\ with everything else downloaded."""
    p = data_dir() / "deps" / "hf-models"; p.mkdir(parents=True, exist_ok=True); return p


def migrate_legacy_models(root: Path | None = None) -> bool:
    """Move the pre-deps <data>\\models folder to <data>\\deps\\hf-models. Rename only; never overwrite."""
    root = root or data_dir()
    old, new = root / "models", root / "deps" / "hf-models"
    if not old.is_dir() or new.exists():
        return False
    new.parent.mkdir(parents=True, exist_ok=True)
    try:
        old.rename(new)
    except OSError:
        return False   # e.g. file in use; leave it, try again next launch
    return True


def _deps_model():
    """Path of the pinned, hash-verified model from deps (only the 'small' model is pinned)."""
    from . import deps
    if MODEL_NAME != "small":
        return None
    p = deps.tool_path("whisper-small")
    return p.parent if p else None


def model_ready() -> bool:
    if _deps_model():
        return True
    return any((model_dir()).glob(f"models--Systran--faster-whisper-{MODEL_NAME}/snapshots/*/model.bin"))


def ensure_model(progress=_noop):
    """Download the faster-whisper model on first use, reporting byte progress."""
    global _model
    with _model_lock:
        if _model is not None:
            return _model
        if MODEL_NAME == "small":
            from . import deps
            path = deps.install(deps.get("whisper-small"), progress=lambda s, p, m: progress("model", p, m))
            progress("model", 100, "Loading speech model")
            from faster_whisper import WhisperModel
            _model = WhisperModel(str(path.parent), device="cpu", compute_type="int8")
            return _model
        from huggingface_hub import snapshot_download, HfApi
        repo = f"Systran/faster-whisper-{MODEL_NAME}"
        if not model_ready():
            progress("model", 0, f"Downloading speech model ({MODEL_NAME}, one-time)")
            try:
                total = sum((f.size or 0) for f in HfApi().model_info(repo, files_metadata=True).siblings)
            except Exception:
                total = 0
            done = threading.Event()

            def watch():
                while not done.wait(0.5):
                    got = sum(f.stat().st_size for f in model_dir().rglob("*") if f.is_file())
                    if total:
                        progress("model", min(99, got / total * 100), f"Downloading speech model ({got>>20} / {total>>20} MB)")
            t = threading.Thread(target=watch, daemon=True); t.start()
            try:
                snapshot_download(repo, cache_dir=str(model_dir()))
            finally:
                done.set()
        progress("model", 100, "Loading speech model")
        from faster_whisper import WhisperModel
        _model = WhisperModel(MODEL_NAME, device="cpu", compute_type="int8", download_root=str(model_dir()))
        return _model


def to_wav(src: Path, dst: Path) -> Path:
    subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(src), "-ac", "1", "-ar", "16000", str(dst)],
                   check=True, **_nowin())
    return dst


def _nowin():
    if sys.platform == "win32":
        return {"creationflags": 0x08000000}
    return {}


def media_duration(path: Path) -> float:
    import wave
    with wave.open(str(path)) as w:
        return w.getnframes() / float(w.getframerate())


def transcribe_local(audio: Path, progress=_noop) -> tuple[list[Segment], str]:
    model = ensure_model(progress)
    wav = to_wav(audio, audio.with_suffix(".16k.wav"))
    dur = media_duration(wav) or 1
    progress("transcribe", 0, "Transcribing on this computer")
    import wave, numpy as np
    with wave.open(str(wav)) as w:   # decode ourselves: avoids PyAV version issues
        pcm = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
    segs_iter, info = model.transcribe(pcm, vad_filter=True)
    out = []
    for s in segs_iter:
        out.append(Segment(s.start, s.end, s.text.strip()))
        progress("transcribe", min(99, s.end / dur * 100), "Transcribing on this computer")
    return out, info.language


def transcribe_openai(audio: Path, progress=_noop) -> tuple[list[Segment], str]:
    """Optional cloud path; only used when OPENAI_API_KEY is set and the user opts in."""
    import urllib.request
    key = os.environ["OPENAI_API_KEY"]
    progress("transcribe", None, "Transcribing with OpenAI")
    mp3 = audio.with_suffix(".up.mp3")
    subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(audio), "-ac", "1", "-b:a", "48k", str(mp3)],
                   check=True, **_nowin())
    if mp3.stat().st_size > 24 * 1024 * 1024:
        raise RuntimeError("Audio too long for OpenAI upload limit; use local transcription.")
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in (("model", "whisper-1"), ("response_format", "verbose_json")):
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.mp3\"\r\nContent-Type: audio/mpeg\r\n\r\n".encode())
    body = b"".join(parts) + mp3.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request("https://api.openai.com/v1/audio/transcriptions", data=body, method="POST",
                                 headers={"Authorization": f"Bearer {key}",
                                          "Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=600) as r:
        j = json.loads(r.read())
    segs = [Segment(s["start"], s["end"], s["text"].strip()) for s in j.get("segments", [])]
    if not segs and j.get("text"):
        segs = [Segment(0, 0, j["text"].strip())]
    return segs, j.get("language", "")


def transcribe_file(audio: Path, engine="local", progress=_noop):
    if engine == "openai" and os.environ.get("OPENAI_API_KEY"):
        segs, lang = transcribe_openai(audio, progress)
        return segs, lang, "whisper-1"
    segs, lang = transcribe_local(audio, progress)
    return segs, lang, MODEL_NAME


def youtube_transcript(url: str, engine="local", progress=_noop, force_audio=False) -> Transcript:
    """Captions first (human, then auto; youtube-transcript-api, then yt-dlp subtitles), then
    audio + local whisper. `method` records which path produced the text. Private, members-only,
    age-gated and live videos raise YouTubeUnavailable with a plain message: no workaround."""
    vid = youtube_id(url)
    if not vid:
        raise ValueError("That doesn't look like a YouTube link.")
    canon = f"https://www.youtube.com/watch?v={vid}"
    progress("captions", None, "Looking for captions")
    info = youtube_info(canon)
    title = info.get("title") or canon
    caps = None
    if not force_audio:
        caps = youtube_captions(vid) or ytdlp_captions(info)
    if caps and caps[0]:
        segs, meta = caps
        method, lang = meta.split("|", 1)
        m = "auto_captions" if "auto" in method else "captions"
        return Transcript(uuid.uuid4().hex[:12], "youtube", canon, title, m, lang, time.time(), segs)
    progress("download", 0, "No captions found, downloading audio")
    with tempfile.TemporaryDirectory() as td:
        audio = youtube_audio(canon, Path(td), progress)
        segs, lang, eng = transcribe_file(audio, engine, progress)
    note = "" if force_audio else "This video has no captions, so the text was transcribed from its audio."
    return Transcript(uuid.uuid4().hex[:12], "youtube", canon, title, "whisper", lang, time.time(), segs, note, eng)


def clean_url(url: str) -> str:
    """Drop query and fragment (they can carry session tokens). YouTube links keep only the video id.
    AP Classroom links keep path plus the `apd` and `unit` identifiers (not other params)."""
    if not url:
        return url
    vid = youtube_id(url)
    if vid:
        return f"https://www.youtube.com/watch?v={vid}"
    if is_collegeboard_url(url):
        from . import collegeboard
        return collegeboard.clean_collegeboard_url(url)
    from urllib.parse import urlsplit, urlunsplit
    p = urlsplit(url)
    return urlunsplit((p.scheme, p.netloc, p.path, "", ""))


# ---------- history ----------
class History:
    def __init__(self, root: Path | None = None):
        base = root or data_dir()
        self.root = base / "history"
        old = base / "transcripts"          # pre-packaging location; move once, never overwrite
        if old.is_dir() and not self.root.exists():
            try:
                old.rename(self.root)
            except OSError:
                pass                         # leave it; a fresh history dir is created below
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, t: Transcript):
        t.url = clean_url(t.url)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=f".{t.id}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(t.to_dict(), ensure_ascii=False))
            os.replace(tmp, self.root / f"{t.id}.json")   # atomic: old file or new file, never a partial one
        except BaseException:
            Path(tmp).unlink(missing_ok=True); raise

    def get(self, tid: str) -> Transcript:
        if not re.fullmatch(r"[0-9a-f]{12}", tid):
            raise KeyError(tid)
        return Transcript.from_dict(json.loads((self.root / f"{tid}.json").read_text(encoding="utf-8")))

    def list(self):
        items = []
        for p in self.root.glob("*.json"):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                items.append(api_view({k: d[k] for k in ("id", "source", "url", "title", "method", "created")})
                             | {"words": sum(len(s["text"].split()) for s in d["segments"])})
            except Exception:
                continue
        return sorted(items, key=lambda x: -x["created"])

    def delete(self, tid: str):
        self.get(tid)
        (self.root / f"{tid}.json").unlink()


# ---------- exports ----------
def ts(sec: float) -> str:
    sec = int(sec); h, r = divmod(sec, 3600); m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def paragraphs(t: Transcript, stamps: bool):
    if stamps:
        return [f"[{ts(s.start)}] {s.text}" for s in t.segments]
    # merge into ~readable paragraphs
    out, cur = [], []
    for s in t.segments:
        cur.append(s.text)
        if len(" ".join(cur)) > 600 or s.text.endswith((".", "?", "!")) and len(" ".join(cur)) > 350:
            out.append(" ".join(cur)); cur = []
    if cur:
        out.append(" ".join(cur))
    return out


def safe_name(title: str) -> str:
    n = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", title).strip().rstrip(".")
    return (n[:80] or "transcript")


def export(t: Transcript, fmt: str, dest_dir: Path, stamps=True) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    base = dest_dir / f"{safe_name(t.title)}.{ 'md' if fmt == 'markdown' else fmt}"
    if base.is_symlink():   # never write through an existing symlink
        raise PermissionError("A link with that file name already exists in the folder.")
    paras = paragraphs(t, stamps)
    header = [t.title, t.url, f"Source: {t.source} · Method: {t.method}"]
    if fmt == "txt":
        base.write_text("\n".join(header) + "\n\n" + "\n\n".join(paras) + "\n", encoding="utf-8")
    elif fmt == "markdown":
        base.write_text(f"# {t.title}\n\n<{t.url}>  \n*Source: {t.source} · Method: {t.method}*\n\n"
                        + "\n\n".join(paras) + "\n", encoding="utf-8")
    elif fmt == "docx":
        import docx
        d = docx.Document(); d.add_heading(t.title, 1)
        d.add_paragraph(t.url); d.add_paragraph(header[2]).italic = True
        for p in paras:
            d.add_paragraph(p)
        d.save(str(base))
    elif fmt == "pdf":
        from fpdf import FPDF
        pdf = FPDF(); pdf.set_auto_page_break(True, 15); pdf.add_page()
        font = _unicode_font()
        if font:
            pdf.add_font("U", "", font); fam = "U"
        else:
            fam = "Helvetica"
        clean = (lambda s: s) if font else (lambda s: s.encode("latin-1", "replace").decode("latin-1"))
        pdf.set_font(fam, size=16); pdf.multi_cell(0, 8, clean(t.title)); pdf.ln(2)
        pdf.set_font(fam, size=9); pdf.multi_cell(0, 5, clean(t.url + "\n" + header[2])); pdf.ln(4)
        pdf.set_font(fam, size=11)
        for p in paras:
            pdf.multi_cell(0, 6, clean(p)); pdf.ln(2)
        pdf.output(str(base))
    else:
        raise ValueError(fmt)
    return base


def _unicode_font():
    for c in (r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if os.path.exists(c):
            return c
    return None
