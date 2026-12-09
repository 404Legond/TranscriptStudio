"""Local HTTP API + static UI (bound to 127.0.0.1 only)."""
from __future__ import annotations
import json, os, threading, traceback, uuid, tempfile, base64, binascii, secrets, hmac, shutil
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from . import core, deps, ramsey, collegeboard

UI = Path(__file__).parent / "ui"
JOBS: dict[str, dict] = {}
HIST = None

# ---- local API hardening ----
TOKEN_HEADER = "X-TS-Token"
TOKEN = ""                             # set by serve() on each launch; injected into the UI page only
PORT = 0
MAX_BODY = 2 << 20                     # 2 MB for ordinary JSON requests
MAX_AUDIO_BODY = 200 << 20             # 200 MB for base64 lesson audio
MAX_CUES = 20000                       # for caption uploads (used by the Ramsey captions endpoint)
MAX_TEXT_CHARS = 2000                  # per caption cue
EXPORT_DIRS: set[str] = set()          # folders the user picked in the native dialog this session


def allow_export_dir(d) -> None:
    """Called in-process by the native folder picker; only these folders (plus the default) accept exports."""
    EXPORT_DIRS.add(os.path.realpath(str(d)))


def export_dir(requested) -> Path:
    default = Path(core.data_dir()) / "exports"
    if not requested:
        return default
    real = os.path.realpath(str(requested))
    if real in EXPORT_DIRS or real == os.path.realpath(str(default)):
        return Path(real)
    raise PermissionError("Exports can only go to a folder you picked.")


class HTTPError(Exception):
    def __init__(self, code, msg): super().__init__(msg); self.code, self.msg = code, msg


def check_cues(cues) -> None:
    """Size limits for an uploaded caption track (used by the Ramsey captions endpoint)."""
    if not isinstance(cues, list) or len(cues) > MAX_CUES:
        raise HTTPError(413, "caption track too large")
    for c in cues:
        if isinstance(c, dict) and len(str(c.get("text", ""))) > MAX_TEXT_CHARS:
            raise HTTPError(413, "caption cue too long")


def _allowed_hosts():
    return {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


def _job(fn, *a, cleanup=None):
    jid = uuid.uuid4().hex[:8]
    job = {"id": jid, "state": "running", "stage": "start", "pct": None, "msg": "Starting", "result": None, "error": None}
    JOBS[jid] = job

    def prog(stage, pct, msg):
        job.update(stage=stage, pct=pct, msg=msg)

    def run():
        try:
            t = fn(*a, progress=prog)
            if not t.segments:
                raise RuntimeError("No speech was found, so there is no transcript.")
            HIST.save(t); job.update(state="done", result=t.id, msg="Done")
        except Exception as e:
            traceback.print_exc(); job.update(state="error", error=str(e) or type(e).__name__)
        finally:
            if cleanup:
                shutil.rmtree(cleanup, ignore_errors=True)
    threading.Thread(target=run, daemon=True).start()
    return job


def ramsey_from_audio(path: Path, url: str, title: str, engine: str, progress=core._noop):
    segs, lang, method = core.transcribe_file(path, engine, progress)
    import time
    return core.Transcript(uuid.uuid4().hex[:12], ramsey.SOURCE, url, title or "Ramsey lesson", ramsey.METHOD_WHISPER, lang,
                           time.time(), segs, note="Captured from the lesson media your signed-in session played.",
                           engine=method)


RAMSEY_DECISIONS: dict[str, str] = {}   # window id -> last decide() action; consumed once by /api/ramsey/audio


def record_ramsey_decision(window_id: str, action: str):
    RAMSEY_DECISIONS[window_id] = action


COLLEGEBOARD_DECISIONS: dict[str, str] = {}


def record_collegeboard_decision(window_id: str, action: str):
    COLLEGEBOARD_DECISIONS[window_id] = action


def collegeboard_from_audio(path: Path, url: str, title: str, engine: str, progress=core._noop):
    segs, lang, method = core.transcribe_file(path, engine, progress)
    import time
    return core.Transcript(uuid.uuid4().hex[:12], collegeboard.SOURCE, url, title or "AP Classroom video",
                           collegeboard.METHOD_WHISPER, lang, time.time(), segs,
                           note="Captured from the video your signed-in session played.", engine=method)


# Exact allowlist: request path -> (fixed file, content type). Request text is never joined into a path.
STATIC = {
    "/ui/app.js": (UI / "app.js", "text/javascript; charset=utf-8"),
    "/ui/stops.js": (UI / "stops.js", "text/javascript; charset=utf-8"),
    "/ui/app.css": (UI / "app.css", "text/css; charset=utf-8"),
    "/ui/logo.png": (UI / "logo.png", "image/png"),
}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


DRAIN_CAP = 1 << 20   # max unread request bytes swallowed before an error reply


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff"); self.send_header("Cache-Control", "no-store")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", CSP)
        self.end_headers(); self.wfile.write(body)

    def _guard(self, api: bool) -> str | None:
        """Returns an error string if the request must be refused."""
        if self.headers.get("Host", "") not in _allowed_hosts():
            return "bad host"
        origin = self.headers.get("Origin")
        if origin is not None and origin not in {f"http://{h}" for h in _allowed_hosts()}:
            return "bad origin"
        if api and (not TOKEN or not hmac.compare_digest(self.headers.get(TOKEN_HEADER) or "", TOKEN)):
            return "bad token"   # -> 401
        return None

    def _discard_body(self):
        """Before refusing a request, read a small unread body so the client is not reset
        (Windows aborts the connection with WSAECONNABORTED if unread data is pending on close).
        Large or unknown bodies are not read; the connection is closed instead."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if getattr(self, "_body_read", False):
            return
        self._body_read = True
        if 0 < n <= DRAIN_CAP:
            self.rfile.read(n)
        elif n != 0:
            self.close_connection = True

    def _body(self, limit=MAX_BODY):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise HTTPError(415, "Content-Type must be application/json")
        try:
            n = int(self.headers.get("Content-Length"))
        except (TypeError, ValueError):
            raise HTTPError(411, "Content-Length required")
        if n < 0 or n > limit:
            raise HTTPError(413, "request too large")
        self._body_read = True
        b = json.loads(self.rfile.read(n) or b"{}")
        if not isinstance(b, dict):
            raise ValueError("JSON object required")
        return b

    def do_GET(self):
        p = self.path.split("?")[0]
        bad = self._guard(api=p.startswith("/api/"))
        if bad:
            return self._send(401 if bad == "bad token" else 403, {"error": bad})
        try:
            if p in ("/", "/index.html"):
                html = (UI / "index.html").read_text(encoding="utf-8").replace("__TS_TOKEN__", TOKEN)
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            if p in STATIC:
                f, ctype = STATIC[p]
                return self._send(200, f.read_bytes(), ctype)
            if p == "/api/status":
                return self._send(200, {"openai": bool(os.environ.get("OPENAI_API_KEY")), "model_ready": core.model_ready(),
                                        "model": core.MODEL_NAME})
            if p == "/api/deps":
                return self._send(200, {"deps": deps.status(), "job": dict(deps.STATE)})
            if p == "/api/history":
                return self._send(200, HIST.list())
            if p.startswith("/api/job/"):
                return self._send(200, JOBS[p.rsplit("/", 1)[1]])
            if p.startswith("/api/transcript/"):
                return self._send(200, core.api_view(HIST.get(p.rsplit("/", 1)[1]).to_dict()))
        except KeyError:
            return self._send(404, {"error": "not found"})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        p = self.path.split("?")[0]
        self._body_read = False
        bad = self._guard(api=True)
        if bad:
            self._discard_body()
            return self._send(401 if bad == "bad token" else 403, {"error": bad})
        try:
            b = self._body(MAX_AUDIO_BODY if p in ("/api/ramsey/audio", "/api/collegeboard/audio") else MAX_BODY)
            if p == "/api/deps/cancel":
                return self._send(200, deps.cancel_install())
            if p == "/api/deps/install":
                return self._send(200, deps.start_install())
            if p == "/api/youtube":
                return self._send(200, _job(core.youtube_transcript, b["url"], b.get("engine", "local")))
            if p == "/api/ramsey/captions":   # cues read from the player's own textTracks
                tr = b.get("track")
                if not isinstance(tr, dict) or ramsey.pick_track([tr]) is None:
                    return self._send(400, {"error": "not a caption track"})
                check_cues(tr.get("cues"))
                return self._send(200, _job(lambda progress=core._noop: ramsey.captions_transcript(
                    tr, b.get("url", ""), b.get("title", ""), b.get("duration"))))
            if p == "/api/ramsey/audio":   # base64 webm from the in-page MediaRecorder (non-DRM only)
                if RAMSEY_DECISIONS.pop(str(b.get("window")), None) != "capture":
                    return self._send(403, {"error": "audio refused: the last check for this window did not allow capture"})
                try:
                    raw = base64.b64decode(b["data"], validate=True)   # decode first: bad input never creates a temp dir
                except (binascii.Error, TypeError, ValueError):
                    return self._send(400, {"error": "audio is not valid base64"})
                d = tempfile.mkdtemp(prefix="ts-audio-")
                try:
                    tmp = Path(d) / "lesson.webm"; tmp.write_bytes(raw)
                    return self._send(200, _job(ramsey_from_audio, tmp, b.get("url", ""), b.get("title", ""),
                                                b.get("engine", "local"), cleanup=d))
                except BaseException:
                    shutil.rmtree(d, ignore_errors=True); raise
            if p == "/api/collegeboard":   # instant: Wistia embed JSON captions for the apd= id
                url = (b.get("url") or "").strip()
                if not core.is_collegeboard_url(url):
                    return self._send(400, {"error": "That doesn't look like an AP Classroom link."})
                if not collegeboard.apd_of(url):
                    return self._send(200, {"need_signin": True,
                                            "error": "This link doesn't name a specific video. A window will open so you can pick one."})
                return self._send(200, _job(collegeboard.transcript_from_embed, url))
            if p == "/api/collegeboard/captions":
                tr = b.get("track")
                if not isinstance(tr, dict) or ramsey.pick_track([tr]) is None:
                    return self._send(400, {"error": "not a caption track"})
                check_cues(tr.get("cues"))
                return self._send(200, _job(lambda progress=core._noop: collegeboard.captions_transcript(
                    tr, b.get("url", ""), b.get("title", ""), b.get("duration"))))
            if p == "/api/collegeboard/audio":
                if COLLEGEBOARD_DECISIONS.pop(str(b.get("window")), None) != "capture":
                    return self._send(403, {"error": "audio refused: the last check for this window did not allow capture"})
                try:
                    raw = base64.b64decode(b["data"], validate=True)
                except (binascii.Error, TypeError, ValueError):
                    return self._send(400, {"error": "audio is not valid base64"})
                d = tempfile.mkdtemp(prefix="ts-audio-")
                try:
                    tmp = Path(d) / "lesson.webm"; tmp.write_bytes(raw)
                    return self._send(200, _job(collegeboard_from_audio, tmp, b.get("url", ""), b.get("title", ""),
                                                b.get("engine", "local"), cleanup=d))
                except BaseException:
                    shutil.rmtree(d, ignore_errors=True); raise
            if p == "/api/export":
                t = HIST.get(b["id"])
                dest = export_dir(b.get("dir"))
                out = core.export(t, b["fmt"], dest, b.get("stamps", True))
                if os.path.dirname(os.path.realpath(out)) != os.path.realpath(dest):
                    raise PermissionError("Export left the folder you picked.")
                return self._send(200, {"path": str(out)})
            if p == "/api/delete":
                HIST.delete(b["id"]); return self._send(200, {"ok": True})
        except HTTPError as e:
            self._discard_body()
            return self._send(e.code, {"error": e.msg})
        except OverflowError as e:
            self._discard_body()
            return self._send(413, {"error": str(e)})
        except PermissionError as e:
            return self._send(403, {"error": str(e)})
        except KeyError as e:
            return self._send(404, {"error": f"missing {e}"})
        except Exception:
            traceback.print_exc()   # details stay in the local log, not in the response
            return self._send(400, {"error": "bad request"})
        self._send(404, {"error": "not found"})


def serve(port=0, history=None):
    global HIST, PORT, TOKEN
    TOKEN = secrets.token_urlsafe(32)
    HIST = history or core.History()
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    PORT = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
