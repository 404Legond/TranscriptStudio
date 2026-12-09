"""Ramsey lane: the user signs into THEIR OWN account in an app window and plays the lesson.

Order of preference (all inside the user's own signed-in session):
  1. Captions Ramsey's player already provides (HTML5 textTracks) -> source "ramsey", method "captions".
  2. Only if there are no usable captions AND the media is same-origin, not DRM-protected and
     HTMLMediaElement.captureStream() exists: record that element's own audio and transcribe
     it locally -> source "ramsey", method "whisper".
  3. Otherwise stop with a plain message. Nothing is recorded.

Never: system / loopback / screen audio (no getDisplayMedia, no WASAPI loopback), no DRM or
access bypass. The page script only *detects*; the decision is made by `decide()` below so it
can be unit-tested without a browser.
"""
from __future__ import annotations

import html
import secrets
import re
import time
import uuid

SOURCE = "ramsey"
# Per-launch secret marker proving the before_load listeners ran. Never logged or shown.
EARLY_MARK = secrets.token_hex(16)
METHOD_CAPTIONS = "captions"
METHOD_WHISPER = "whisper"
ALLOWED = {(SOURCE, METHOD_CAPTIONS), (SOURCE, METHOD_WHISPER)}
# Stop reasons that also show the main window's "can't transcribe" notice.
NOTIFY_STOPS = {"drm", "drm_unknown", "unknown_player", "no_capture"}

MSG = {
    "drm_unknown": "The app couldn't confirm this lesson is free of DRM. Nothing was recorded.",
    "no_media": "No lesson player found on this page yet. Open the lesson, press play, then press Start.",
    "drm": "This lesson is DRM-protected and Ramsey's player didn't provide captions we can read, "
           "so it can't be transcribed. Nothing was recorded.",
    "cross_origin": "This lesson plays in an embedded player from another site, which the app can't "
                    "safely inspect (it may be DRM-protected). Nothing was recorded.",
    "no_capture": "This player doesn't allow its audio to be captured (captureStream is unavailable). "
                  "Nothing was recorded.",
    "not_playing": "Press play on the lesson first, then press Start.",
    "captions": "Using the captions Ramsey's player provides.",
    "capture": "No captions were found. Capturing the lesson's own audio; let it play to the end.",
}

ENGLISH = ("en", "en-us", "en-gb", "english")


# ---------------- pure logic (unit-tested) ----------------

def pick_track(tracks: list[dict]) -> dict | None:
    """Choose the best caption track: English captions > English subtitles > any captions > any.
    A track is {"language","kind","label","cues":[{start,end,text}]}; tracks without cues are ignored."""
    usable = [t for t in tracks or [] if t.get("cues") and (t.get("kind") or "subtitles") in ("captions", "subtitles")]
    if not usable:
        return None

    def is_en(t):
        lang = (t.get("language") or "").lower()
        return lang in ENGLISH or lang.startswith("en-") or (t.get("label") or "").lower().startswith("english")

    def rank(t):
        return (0 if is_en(t) else 1, 0 if t.get("kind") == "captions" else 1, -len(t["cues"]))
    return sorted(usable, key=rank)[0]


_TAG = re.compile(r"<[^>]+>")


def clean_text(s: str) -> str:
    s = _TAG.sub("", s or "")            # WebVTT voice/class/timestamp tags
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def parse_cues(cues: list[dict]) -> list[dict]:
    """Normalize raw cues: clean text, drop empties/invalid times, sort, drop exact and
    rolling-caption duplicates (a cue repeating the previous text), merge contiguous repeats."""
    out: list[dict] = []
    norm = []
    for c in cues or []:
        try:
            s, e = float(c["start"]), float(c["end"])
        except (KeyError, TypeError, ValueError):
            continue
        t = clean_text(c.get("text", ""))
        if not t or s < 0 or e < s:
            continue
        norm.append({"start": s, "end": e, "text": t})
    norm.sort(key=lambda c: (c["start"], c["end"]))
    for c in norm:
        if out:
            p = out[-1]
            if c["text"] == p["text"] and c["start"] <= p["end"] + 0.05:
                p["end"] = max(p["end"], c["end"]); continue
            if c["text"].startswith(p["text"]) and c["start"] <= p["end"] + 0.05:   # roll-up growth
                p["text"], p["end"] = c["text"], max(p["end"], c["end"]); continue
            if p["text"].endswith(c["text"]) and c["start"] <= p["end"]:
                p["end"] = max(p["end"], c["end"]); continue
        out.append(dict(c))
    return out


def merge_cues(cues: list[dict], max_gap: float = 1.0, max_len: float = 20.0) -> list[dict]:
    """Join short consecutive cues into readable segments (gap <= max_gap s, length <= max_len s)."""
    segs: list[dict] = []
    for c in parse_cues(cues):
        if segs and c["start"] - segs[-1]["end"] <= max_gap and c["end"] - segs[-1]["start"] <= max_len:
            segs[-1]["text"] += " " + c["text"]; segs[-1]["end"] = max(segs[-1]["end"], c["end"])
        else:
            segs.append(dict(c))
    return segs


def coverage(cues: list[dict], duration: float | None) -> float | None:
    if not cues or not duration or duration <= 0:
        return None
    return min(1.0, max(c["end"] for c in cues) / duration)


# ---- JW Player captions (Ramsey Classroom renders captions itself; video.textTracks has none) ----
VTT_HOST = "cdn.ramseysolutions.net"
VTT_CAP = 2 << 20   # == server.MAX_BODY (test-enforced; server imports this module, so no import here)


def vtt_url_allowed(url) -> bool:
    """Only https://cdn.ramseysolutions.net/... ending in .vtt (no other host, port, userinfo or scheme)."""
    from urllib.parse import urlsplit
    try:
        p = urlsplit(str(url))
        return (p.scheme == "https" and p.hostname == VTT_HOST and p.port is None and not p.username
                and p.netloc == VTT_HOST and p.path.lower().endswith(".vtt"))
    except ValueError:
        return False


_VTT_TIME = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")


def _vtt_secs(s: str) -> float:
    m = _VTT_TIME.fullmatch(s.strip())
    if not m:
        raise ValueError(s)
    h, mi, se, ms = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(se) + int(ms.ljust(3, "0")) / 1000


def parse_vtt(text: str) -> list[dict]:
    """WebVTT -> [{start,end,text}]. Skips header, NOTE/STYLE/REGION blocks and malformed cues."""
    cues = []
    for block in re.split(r"\r?\n\r?\n+", (text or "").replace("\ufeff", "")):
        lines = [l for l in block.splitlines() if l.strip()]
        i = next((k for k, l in enumerate(lines) if "-->" in l), None)
        if i is None:
            continue
        a, _, b = lines[i].partition("-->")
        try:
            start, end = _vtt_secs(a), _vtt_secs(b.strip().split()[0] if b.strip() else "")
        except (ValueError, IndexError):
            continue
        body = "\n".join(lines[i + 1:])       # cue settings (align/line/position/size) were dropped above
        if not _has_words(body):                # only punctuation / whitespace / zero-width chars
            continue
        cues.append({"start": start, "end": end, "text": body})
    return cues


_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"), None)


def _has_words(s: str) -> bool:
    s = _TAG.sub("", s or "").translate(_ZERO_WIDTH)
    return any(ch.isalnum() for ch in s)


def label_language(label) -> str:
    """JW tracks here carry no language code, only a label: English -> en, Spanish -> es."""
    w = re.split(r"[^a-zñ]+", str(label or "").lower())
    if any(x in w for x in ("english", "eng", "en")):
        return "en"
    if any(x in w for x in ("spanish", "español", "espanol", "spa", "es")):
        return "es"
    return ""


def slim_jw_tracks(tracks) -> list[dict]:
    """Keep only {kind,label,file}; JW track objects carry huge 'data' arrays that must never cross the bridge."""
    out = []
    for t in tracks if isinstance(tracks, list) else []:
        if isinstance(t, dict):
            out.append({k: (t.get(k) if isinstance(t.get(k), str) else "") for k in ("kind", "label", "file")})
    return out


def _lang_of(t: dict) -> str:
    return (label_language(t.get("label")) + " " + (t.get("label") or "")).lower()


def strip_url(url) -> str:
    """URL without ?query or #fragment (signed CDN params never get stored)."""
    from urllib.parse import urlsplit, urlunsplit
    try:
        p = urlsplit(str(url or ""))
    except ValueError:
        return ""
    return urlunsplit((p.scheme, p.netloc, p.path, "", ""))


def jw_pick(tracks: list[dict], pref_lang: str | None = None) -> dict | None:
    """From jwplayer().getPlaylistItem().tracks: captions/subtitles with an allowlisted file only.
    Preferred language (language code or label) first, then English, then the JW default, then the first."""
    ok = [t for t in tracks or [] if isinstance(t, dict) and (t.get("kind") in ("captions", "subtitles"))
          and vtt_url_allowed(t.get("file"))]
    if not ok:
        return None
    names = {"en": ("en", "eng", "english"), "es": ("es", "spa", "spanish", "español", "espanol")}

    def matches(t, code):
        code = (code or "").lower().split("-")[0]
        if not code:
            return False
        words = re.split(r"[^a-zñ]+", _lang_of(t))
        return any(w in words for w in names.get(code, (code,)))
    for code in (pref_lang, "en"):
        hit = [t for t in ok if matches(t, code)]
        if hit:
            return hit[0]
    return next((t for t in ok if t.get("default")), ok[0])


def jw_caption_track(state: dict) -> tuple[dict | None, str]:
    """Turn the page's JW fetch result into a caption track, or (None, reason) to fall through.
    state["jw_tracks"]: JW track list; state["jw_fetch"]: {file, ok, status, final_url, text, too_large, error}."""
    from . import server
    pick = jw_pick(slim_jw_tracks(state.get("jw_tracks")), state.get("pref_lang"))
    if not pick:
        return None, "no_jw_captions"
    f = state.get("jw_fetch") or {}
    want = strip_url(pick.get("file"))          # the page fetches the URL without ?query / #fragment
    if not want or not vtt_url_allowed(want) or f.get("file") != want:
        return None, "not_fetched"
    if not f.get("ok") or f.get("error"):
        return None, "fetch_failed"            # CORS / network / HTTP error: no retry by any other route
    if not vtt_url_allowed(f.get("final_url")) or strip_url(f.get("final_url")) != want:
        return None, "redirect_off_host"
    text = f.get("text")
    if f.get("too_large") or not isinstance(text, str) or len(text.encode("utf-8")) > server.MAX_BODY:
        return None, "too_large"
    cues = parse_vtt(text)
    try:
        server.check_cues(cues)
    except server.HTTPError:
        return None, "too_many_cues"
    lang = label_language(pick.get("label")) or "en"
    return {"language": lang, "kind": "captions", "label": pick.get("label") or "",
            "file": want, "cues": cues}, "ok"


def media_safety(state: dict) -> tuple[bool | None, str]:
    """Capture is allowed only for: a same-origin URL source, or a blob/MediaSource source with
    mediaKeys null AND no EME request AND no 'encrypted' event AND no JW drm config.
    Returns True / False / None (unknown -> drm_unknown)."""
    kind = state.get("media_kind")
    if kind == "url":
        return (True, "ok") if state.get("same_origin_media") is True else (False, "unknown_player")
    if kind == "blob":
        flags = [state.get(k) for k in ("media_keys", "eme_requested", "encrypted_seen", "jw_drm")]
        if any(v is None for v in flags) or any(not isinstance(v, bool) for v in flags):
            return None, "drm_unknown"
        if any(flags):
            return False, "drm"
        return True, "ok"
    return False, "unknown_player"    # empty / srcObject / missing -> unknown, fail closed


def early_ok(state: dict) -> bool:
    """True only if the Bridge verified a nonce-bearing report from the before_load closure.
    The Bridge sets early_hook itself and discards whatever the page sent for it."""
    return state.get("early_hook") is True


def decide(state: dict) -> dict:
    """state (from DETECT_JS): has_media, playing, same_origin_media, cross_origin_players (int),
    drm (encrypted event seen / mediaKeys set / EME requested), capture_stream (bool), tracks (list).
    Returns {"action": "captions"|"capture"|"stop", "reason", "message", ["track"]}."""
    jw, _ = jw_caption_track(state)
    track = jw if jw and parse_cues(jw["cues"]) else pick_track(state.get("tracks") or [])
    if track and parse_cues(track["cues"]):
        return {"action": "captions", "reason": "captions", "message": MSG["captions"], "track": track}
    # Fail closed: every safety field must be present and explicitly safe. DRM signals (encrypted
    # events / EME requests) are only known if the before_load listeners ran -> otherwise unknown.
    if not early_ok(state):
        return _stop("drm_unknown")
    if "drm" not in state or state["drm"] is None:
        return _stop("drm_unknown")
    if state["drm"]:
        return _stop("drm")
    if "cross_origin_players" not in state or state["cross_origin_players"] is None or state["cross_origin_players"]:
        return _stop("cross_origin", "unknown_player")
    if not state.get("has_media"):
        return _stop("no_media")
    ok, why = media_safety(state)
    if ok is None:
        return _stop("drm_unknown")
    if not ok:
        return _stop("drm") if why == "drm" else _stop("cross_origin", "unknown_player")
    if state.get("capture_stream") is not True:
        return _stop("no_capture")
    if state.get("playing") is not True:
        return _stop("not_playing")
    return {"action": "capture", "reason": "capture", "message": MSG["capture"]}


def _stop(key, reason=None):
    return {"action": "stop", "reason": reason or key, "message": MSG[key]}


def captions_transcript(track: dict, url: str, title: str, duration: float | None = None):
    from . import core
    cues = parse_cues(track["cues"])
    segs = [core.Segment(round(c["start"], 3), round(c["end"], 3), c["text"]) for c in merge_cues(cues)]
    cov = coverage(cues, duration)
    note = "Captions provided by Ramsey's player in your signed-in session."
    if track.get("file"):
        note += f" Captions file: {strip_url(track['file'])}"
    if cov is not None and cov < 0.9:
        note += f" Only about {cov:.0%} of the lesson had caption cues loaded; let it play through and try again for the rest."
    return core.Transcript(uuid.uuid4().hex[:12], SOURCE, url, title or "Ramsey lesson", METHOD_CAPTIONS,
                           (track.get("language") or "en"), time.time(), segs, note=note)


# ---------------- bridge for the Ramsey window ----------------

class Bridge:
    """The ONLY object exposed to the Ramsey window's JS (pywebview js_api): decide + submit audio.
    post(path, body) -> dict talks to the local server; record(window_id, action) stores the last
    decision server-side (one-shot); on_job / on_stop update the main window."""

    def __init__(self, post, record, on_job=lambda jid: None, on_stop=lambda d: None, window_id=None):
        self._post, self._record, self._on_job, self._on_stop = post, record, on_job, on_stop
        self._wid = window_id or uuid.uuid4().hex
        self._early = None   # verified before_load report, or None (unknown)

    def ramsey_early(self, report):
        """Called only by the before_load closure. Accepted only with this launch's nonce; True flags stick."""
        try:
            ok = isinstance(report, dict) and isinstance(report.get("nonce"), str) \
                and secrets.compare_digest(report["nonce"], EARLY_MARK)
        except Exception:
            ok = False
        if not ok:
            return False
        prev = self._early or {"eme_requested": False, "encrypted_seen": False}
        self._early = {k: bool(prev[k] or report.get(k) is True) for k in prev}
        return True

    def ramsey_decide(self, state):
        state = dict(state or {})
        if "jw_tracks" in state:
            state["jw_tracks"] = slim_jw_tracks(state["jw_tracks"])
        for k in ("early_hook", "eme_requested", "encrypted_seen"):   # never trust the page for these
            state.pop(k, None)
        if self._early is not None:
            state.update(early_hook=True, **self._early)
            if self._early["eme_requested"] or self._early["encrypted_seen"]:
                state["drm"] = True          # a seen DRM signal always wins
            # otherwise leave the page's drm value as is (missing/None stays unknown -> drm_unknown)
        d = decide(state)
        self._record(self._wid, d["action"])
        if d["action"] == "captions":
            job = self._post("/api/ramsey/captions", {"track": d.pop("track"), "url": state.get("url", ""),
                                                      "title": state.get("title", ""), "duration": state.get("duration")})
            self._on_job(job["id"])
        elif d["action"] == "stop" and d["reason"] in NOTIFY_STOPS:
            self._on_stop(d)
        return d

    def ramsey_audio(self, b64, url, title):
        job = self._post("/api/ramsey/audio", {"data": b64, "url": url, "title": title, "window": self._wid})
        if "id" in job:
            self._on_job(job["id"])
        return job


# ---------------- page scripts ----------------

# Injected ONLY on pywebview's before_load. Everything lives in a closure: the per-launch nonce and the
# eme/encrypted flags are never put on window. The wrapper is locked (non-writable, non-configurable).
# The closure reports {nonce, eme_requested, encrypted_seen} straight to Python via the bridge's
# ramsey_early(); it captures that function once and re-reports on every change. Python accepts a
# report only if the nonce matches this launch; otherwise the flags stay unknown -> drm_unknown.
_BEFORE_LOAD_TMPL = r"""
(function(){
 const N = '__NONCE__'; let eme = false, enc = false, send = null;
 function report(){ try { if (send) send({nonce: N, eme_requested: eme, encrypted_seen: enc}); } catch(e) {} }
 document.addEventListener('encrypted', function(){ enc = true; report(); }, true);
 try {
   const orig = navigator.requestMediaKeySystemAccess;
   const wrapped = function(){ eme = true; report(); return orig.apply(navigator, arguments); };
   if (orig) Object.defineProperty(navigator, 'requestMediaKeySystemAccess', {value: wrapped, writable: false, configurable: false});
 } catch(e) {}
 function hook(){
   if (send) return true;
   try { const api = window.pywebview && window.pywebview.api; const f = api && api.ramsey_early;
     if (typeof f === 'function') { send = f.bind(api); report(); return true; } } catch(e) {}
   return false;
 }
 if (!hook()) { window.addEventListener('pywebviewready', hook); const t = setInterval(function(){ if (hook()) clearInterval(t); }, 100); }
})();
"""


def before_load_js() -> str:
    return _BEFORE_LOAD_TMPL.replace("__NONCE__", EARLY_MARK)


EARLY_JS = ""   # kept for compatibility; the early listeners now exist only in before_load_js()

CAPTURE_JS = (r"""
(function(){
 if (window.__tsCapture) return; window.__tsCapture = true;
 const bar = document.createElement('div');
 bar.style.cssText='position:fixed;z-index:2147483647;left:50%;top:12px;transform:translateX(-50%);background:#111827;color:#fff;font:13px system-ui;padding:10px 14px;border-radius:10px;box-shadow:0 6px 24px rgba(0,0,0,.3);display:flex;gap:10px;align-items:center';
 bar.innerHTML='<span id="tsMsg">Sign in, open your lesson, press play, then press Start.</span><button id="tsGo" style="background:#2563eb;color:#fff;border:0;border-radius:6px;padding:6px 10px;cursor:pointer">Start</button><button id="tsStop" disabled style="background:#16a34a;color:#fff;border:0;border-radius:6px;padding:6px 10px;cursor:pointer;opacity:.5">Finish &amp; transcribe</button>';
 document.documentElement.appendChild(bar);
 const msg=t=>document.getElementById('tsMsg').textContent=t;
 let rec, chunks=[];
 function media(){ return [...document.querySelectorAll('video,audio')].sort((a,b)=>(b.duration||0)-(a.duration||0))[0]; }
 function crossOriginPlayers(){
   let n=0;
   for (const f of document.querySelectorAll('iframe')) {
     let same=false; try { same = !!(f.contentDocument && f.contentDocument.body); } catch(e) {}
     if (same) continue;
     const r=f.getBoundingClientRect(), allow=(f.getAttribute('allow')||'').toLowerCase();
     if (allow.includes('encrypted-media') || allow.includes('autoplay') || allow.includes('fullscreen') || f.allowFullscreen || (r.width>=200 && r.height>=110)) n++;
   }
   return n;
 }
 function sameOrigin(m){   // blob:/MediaSource/empty src can't be attributed to an origin -> unknown -> false
   if (!m) return false; const src=m.currentSrc||m.src||'';
   if (!src || src.startsWith('blob:') || src.startsWith('mediasource:') || m.srcObject) return false;
   try { return new URL(src, location.href).origin === location.origin; } catch(e) { return false; }
 }
 function mediaKind(m){
   if (!m || m.srcObject) return null; const src=m.currentSrc||m.src||'';
   if (!src) return null;
   if (src.startsWith('blob:') || src.startsWith('mediasource:')) return 'blob';   // NOT same-origin; judged by DRM signals
   return 'url';
 }
 const VTT_CAP=__VTT_CAP__;
 function vttAllowed(u){ try { const x=new URL(u, location.href);
   return x.protocol==='https:' && x.host==='cdn.ramseysolutions.net' && !x.username && x.pathname.toLowerCase().endsWith('.vtt'); } catch(e){ return false; } }
 function jwTracks(){ try { if (!window.jwplayer) return []; const it=jwplayer().getPlaylistItem()||{};
   // only kind/label/file: JW tracks also hold huge 'data' arrays (sideloaded) that must never be serialized
   return (it.tracks||[]).map(t=>({kind:String(t.kind||''), label:String(t.label||''), file:t.file? new URL(t.file, location.href).href : ''}));
 } catch(e){ return []; } }
 function jwDrmState(){   // false ONLY if JW exists and its config (and playlist item) say drm null/absent
   const plain=o=>o!==null && typeof o==='object' && Object.prototype.toString.call(o)==='[object Object]';
   try {
     if (typeof window.jwplayer!=='function') return null;
     const p=jwplayer(); const c=p.getConfig();
     if (!plain(c)) return null;
     if (c.drm!=null) return true;                          // 'key' is ignored on purpose
     const it=(typeof p.getPlaylistItem==='function') ? p.getPlaylistItem() : undefined;
     if (it!==undefined && it!==null) { if (!plain(it)) return null; if (it.drm!=null) return true; }
     return false;
   } catch(e) { return null; }
 }
 function jwPick(ts){   // mirrors ramsey.jw_pick; Python re-checks everything
   const ok=ts.filter(t=>(t.kind==='captions'||t.kind==='subtitles') && vttAllowed(t.file));
   const pref=(navigator.language||'').toLowerCase().split('-')[0];
   const has=(t,c)=>{ const w=(t.label||'').toLowerCase().split(/[^a-zñ]+/);
     const n={en:['en','eng','english'],es:['es','spa','spanish','español','espanol']}[c]||[c]; return n.some(x=>w.includes(x)); };
   return ok.find(t=>pref&&has(t,pref)) || ok.find(t=>has(t,'en')) || ok[0] || null;
 }
 async function jwFetch(t){   // plain in-page fetch, no extra headers, no redirects, nothing written to disk
   if (!t || !vttAllowed(t.file)) return null;
   let u; try { const a=new URL(t.file); u=new URL(t.file); u.search=''; u.hash='';
     if (u.host!==a.host || u.pathname!==a.pathname || !vttAllowed(u.href)) return null; u=u.href; } catch(e) { return null; }
   try { const r=await fetch(u,{credentials:'omit',redirect:'error'});
     const out={file:u, ok:r.ok, status:r.status, final_url:r.url};
     if (!r.ok) return out;
     const len=parseInt(r.headers.get('content-length')||'', 10);
     if (len>VTT_CAP) { out.too_large=true; return out; }   // abort before reading the body
     const text=await r.text();
     if (text.length>VTT_CAP) { out.too_large=true; return out; }
     out.text=text; return out;
   } catch(e){ return {file:t.file, ok:false, error:String(e&&e.name||'fetch failed')}; }
 }
 async function tracks(m){
   if (!m || !m.textTracks) return [];
   const ts=[...m.textTracks].filter(t=>t.kind==='captions'||t.kind==='subtitles');
   ts.forEach(t=>{ if (t.mode==='disabled') t.mode='hidden'; });   // loads cues without showing them
   // Caption cues arrive asynchronously. Poll briefly and return as soon as they exist
   // instead of imposing a fixed 2.5 second delay on every Start click.
   for(let i=0;i<12 && !ts.some(t=>(t.cues||[]).length);i++)
     await new Promise(r=>setTimeout(r,250));
   return ts.map(t=>({language:t.language,kind:t.kind,label:t.label,
     cues:[...(t.cues||[])].map(c=>({start:c.startTime,end:c.endTime,text:c.text||''}))}));
 }
 document.getElementById('tsGo').onclick=async()=>{
   msg('Checking the lesson player…');
   const m=media();
   const jw=jwTracks(); const jwDrm=jwDrmState();
   const state={has_media:!!m, playing:!!(m&&!m.paused), same_origin_media:sameOrigin(m), media_kind:mediaKind(m),
     media_keys: m ? m.mediaKeys!=null : null, jw_drm:jwDrm, 
     jw_tracks:jw, jw_fetch:await jwFetch(jwPick(jw)), pref_lang:navigator.language||'',
     cross_origin_players:crossOriginPlayers(), drm:!!(m&&m.mediaKeys),
     capture_stream:!!(m&&(m.captureStream||m.mozCaptureStream)), duration:m?m.duration:null,
     tracks:await tracks(m), url:location.href, title:document.title};
   const d=await pywebview.api.ramsey_decide(state);
   msg(d.message);
   if (d.action!=='capture') return;
   if (m.mediaKeys) { msg('This lesson is DRM-protected. Nothing was recorded.'); return; }
   let s; try { s=(m.captureStream||m.mozCaptureStream).call(m); } catch(e) { msg("This player doesn't allow its audio to be captured. Nothing was recorded."); return; }
   const a=new MediaStream(s.getAudioTracks());
   if(!a.getAudioTracks().length){ msg('Press play on the lesson first, then press Start.'); return; }
   rec=new MediaRecorder(a,{mimeType:'audio/webm'}); chunks=[];
   rec.ondataavailable=e=>e.data.size&&chunks.push(e.data);
   rec.onstop=()=>{const b=new Blob(chunks,{type:'audio/webm'});const r=new FileReader();r.onload=()=>pywebview.api.ramsey_audio(r.result.split(',')[1],location.href,document.title);r.readAsDataURL(b);msg('Sent to Transcript Studio.');};
   rec.start(5000);
   const st=document.getElementById('tsStop'); st.disabled=false; st.style.opacity=1;
 };
 document.getElementById('tsStop').onclick=()=>{ if(rec&&rec.state!=='inactive') rec.stop(); };
})();
""").replace("__VTT_CAP__", str(VTT_CAP))
