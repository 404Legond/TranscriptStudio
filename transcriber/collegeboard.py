"""College Board AP Classroom lane: the user signs into THEIR OWN College Board
account in an app window and plays an AP Daily / AP Classroom video.

Order of preference (all inside the user's own signed-in session):
  1. Captions the Wistia (or HTML5) player already provides -> source
     "collegeboard", method "captions".
  2. Only if there are no usable captions AND the media is not DRM-protected and
     HTMLMediaElement.captureStream() exists: record that element's own audio and
     transcribe it locally -> source "collegeboard", method "whisper".
  3. Otherwise stop with a plain message. Nothing is recorded.

Never: system / loopback / screen audio (no getDisplayMedia, no WASAPI loopback),
no DRM or access bypass, and no fetching media from a CDN outside the signed-in
page. The page script only *detects*; the decision is made by `decide()` so it
can be unit-tested without a browser.

AP Classroom serves AP Videos through Wistia. College Board's own readiness
check lists wistia.com, fast.wistia.com and embed-ssl.wistia.com as the AP-video
hosts, and the page CSP's media-src is those Wistia HLS/MP4 CDNs (no Widevine
or FairPlay license host). Wistia's public security docs describe access
controls, not EME-based DRM. We still fail closed if EME, mediaKeys, or an
'encrypted' event is seen.
"""
from __future__ import annotations

import html as htmlmod
import json
import urllib.request
import re
import secrets
import time
import uuid
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit, urljoin

from . import ramsey as _ramsey

SOURCE = "collegeboard"
EARLY_MARK = secrets.token_hex(16)
METHOD_CAPTIONS = "captions"
METHOD_WHISPER = "whisper"
ALLOWED = {(SOURCE, METHOD_CAPTIONS), (SOURCE, METHOD_WHISPER)}
NOTIFY_STOPS = {"drm", "drm_unknown", "unknown_player", "no_capture"}

# Wistia hashed ids (the `apd` query param) are 8–16 alphanumeric characters.
APD_RE = re.compile(r"^[A-Za-z0-9]{8,16}$")
COURSE_RE = re.compile(r"^/(\d+)(?:/|$)")

# Caption file hosts we will let the *page* fetch, same-session, redirect:error.
# Taken from College Board's readiness check and the AP Classroom CSP media-src.
VTT_HOSTS = (
    "fast.wistia.com",
    "fast.wistia.net",
    "embed-ssl.wistia.com",
    "embed-fastly.wistia.com",
    "embed-cloudfront.wistia.com",
)
VTT_CAP = _ramsey.VTT_CAP  # == server.MAX_BODY

MSG = {
    "drm_unknown": "The app couldn't confirm this video is free of copy protection. Nothing was recorded.",
    "no_media": "No video found on this page yet. Open an AP Classroom video, press play, then press Start.",
    "drm": "This video is copy-protected and has no captions we can read, so it can't be transcribed. Nothing was recorded.",
    "cross_origin": "This video plays in an embedded player from another site, which the app can't safely inspect (it may be copy-protected). Nothing was recorded.",
    "no_capture": "This player doesn't allow its audio to be captured (captureStream is unavailable). Nothing was recorded.",
    "not_playing": "Press play on the video first, then press Start.",
    "captions": "Using the captions the AP Classroom player provides.",
    "capture": "No captions were found. Capturing the video's own audio; let it play to the end.",
    "no_videos": "No AP Classroom videos were found on this page. Open a unit or a video, then try again.",
}


# ---------------- URL helpers (also used by core.is_collegeboard_url) ----------------

def apd_of(url: str) -> str | None:
    """The `apd` query value if it looks like a Wistia hashed id."""
    try:
        q = parse_qs(urlsplit((url or "").strip()).query)
    except ValueError:
        return None
    v = (q.get("apd") or [None])[0]
    return v if v and APD_RE.fullmatch(v) else None


def unit_of(url: str) -> str | None:
    try:
        q = parse_qs(urlsplit((url or "").strip()).query)
    except ValueError:
        return None
    v = (q.get("unit") or [None])[0]
    return v.strip() if isinstance(v, str) and v.strip() else None


def course_of(url: str) -> str | None:
    try:
        path = urlsplit((url or "").strip()).path or ""
    except ValueError:
        return None
    m = COURSE_RE.match(path)
    return m.group(1) if m else None


def video_url(course: str | None, apd: str, unit: str | None = None,
              base: str = "https://apclassroom.collegeboard.org") -> str:
    """Canonical AP Classroom link for one AP Daily video, keeping course, apd and unit."""
    path = f"/{course}/home" if course and str(course).isdigit() else "/home"
    q = [("apd", apd)]
    if unit is not None and str(unit).strip() != "":
        q.append(("unit", str(unit).strip()))
    return urlunsplit(("https", urlsplit(base).netloc or "apclassroom.collegeboard.org", path, urlencode(q), ""))


def clean_collegeboard_url(url: str) -> str:
    """Keep path + apd + unit; drop other query (may carry session tokens) and the fragment."""
    try:
        p = urlsplit((url or "").strip())
    except ValueError:
        return url or ""
    apd, unit, course = apd_of(url), unit_of(url), course_of(url)
    if apd:
        return video_url(course, apd, unit, base=urlunsplit((p.scheme or "https", p.netloc, "", "", "")))
    # unit page with no specific video
    q = urlencode([("unit", unit)]) if unit else ""
    scheme = p.scheme if p.scheme in ("http", "https") else "https"
    return urlunsplit((scheme, p.netloc.lower(), p.path, q, ""))


# ---------------- video-list discovery (pure, fixture-tested) ----------------

def _title(s: str) -> str:
    t = re.sub(r"\s+", " ", htmlmod.unescape(_ramsey._TAG.sub("", s or ""))).strip()
    return t


def _apd(v) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s if APD_RE.fullmatch(s) else None


def _item(apd: str, title: str = "", url: str = "", unit=None, course=None) -> dict:
    unit = str(unit).strip() if unit is not None and str(unit).strip() != "" else None
    course = str(course).strip() if course and str(course).isdigit() else None
    if not url or not _is_cb_href(url):
        url = video_url(course, apd, unit)
    else:
        # keep a same-host absolute URL; still require a valid apd
        try:
            p = urlsplit(url)
            if not p.scheme:
                url = video_url(course, apd, unit)
            else:
                url = clean_collegeboard_url(url) if apd_of(url) == apd else video_url(course, apd, unit)
        except ValueError:
            url = video_url(course, apd, unit)
    return {"apd": apd, "title": title or f"AP Classroom video ({apd})", "url": url,
            "unit": unit, "course": course}


def _is_cb_href(href: str) -> bool:
    """Same-host AP Classroom path or a full apclassroom.collegeboard.org URL."""
    if not href:
        return False
    try:
        p = urlsplit(href)
    except ValueError:
        return False
    if not p.netloc:
        return bool(p.path)
    host = (p.hostname or "").lower()
    return host == "apclassroom.collegeboard.org" or host.endswith(".apclassroom.collegeboard.org")


def _from_resource(obj: dict, unit=None, course=None, page_url: str = "") -> dict | None:
    """One EmbeddedVideoResource / related-video / carousel entry."""
    if not isinstance(obj, dict):
        return None
    # unwrap {"resource": {...}}
    rec = obj.get("resource") if isinstance(obj.get("resource"), dict) else obj
    unit = obj.get("unit", rec.get("unit", unit))
    course = course or rec.get("course") or rec.get("subjectId") or course_of(page_url)
    # providerVideoId is the Wistia hashed id (same value as the `apd` query param).
    apd = (_apd(rec.get("providerVideoId")) or _apd(rec.get("apd")) or _apd(rec.get("hashedId"))
           or _apd(rec.get("hashed_id")) or _apd(rec.get("mediaId")) or apd_of(str(rec.get("url") or "")))
    # integer videoId / id are College Board resource ids, not Wistia ids
    if not apd:
        return None
    title = _title(rec.get("displayName") or rec.get("title") or rec.get("name") or rec.get("description") or "")
    url = rec.get("url") if isinstance(rec.get("url"), str) else ""
    subunit = rec.get("subunit") or obj.get("subunit")
    if not title and subunit:
        title = _title(str(subunit))
    return _item(apd, title, url, unit=unit, course=course)


def _walk_json(obj, unit=None, course=None, page_url: str = "", out: list | None = None) -> list:
    out = out if out is not None else []
    if isinstance(obj, dict):
        # known wrappers
        for key in ("filteredResources", "videos", "resources", "apdCarouselData", "videoData"):
            if key in obj:
                _walk_json(obj[key], unit=obj.get("unit", unit), course=course, page_url=page_url, out=out)
        item = _from_resource(obj, unit=unit, course=course, page_url=page_url)
        if item:
            out.append(item)
        else:
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    _walk_json(v, unit=obj.get("unit", unit), course=course, page_url=page_url, out=out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_json(v, unit=unit, course=course, page_url=page_url, out=out)
    return out


_HREF = re.compile(r"""(?:href|data-href)\s*=\s*["']([^"']+)["']""", re.I)
_MEDIA_ID = re.compile(r"""<(?:wistia-player)\b[^>]*\bmedia-id\s*=\s*["']([A-Za-z0-9]{8,16})["']""", re.I)
_ASYNC = re.compile(r"""wistia_async_([A-Za-z0-9]{8,16})""")
_DATA_APD = re.compile(r"""data-(?:apd|media-id|hashed-id)\s*=\s*["']([A-Za-z0-9]{8,16})["']""", re.I)
_A_TAG = re.compile(r"""<a\b([^>]*)>(.*?)</a>""", re.I | re.S)


def parse_video_list(html: str | None = None, data=None, page_url: str = "") -> list[dict]:
    """Discover AP Daily videos on a unit (or video) page.

    Accepts saved HTML and/or a JSON object shaped like AP Classroom's
    `filteredResources` / `relatedVideos` / `apdCarouselData` payloads.
    Returns unique items in document order: {apd, title, url, unit, course}.
    External hosts and invalid ids are dropped. The page URL's own `apd`, if
    any, is included (and listed first when it also appears in the page).
    """
    course = course_of(page_url)
    unit = unit_of(page_url)
    found: list[dict] = []

    if data is not None:
        found.extend(_walk_json(data, unit=unit, course=course, page_url=page_url))

    if html:
        for m in _A_TAG.finditer(html):
            attrs, body = m.group(1), m.group(2)
            hm = _HREF.search(attrs)
            if not hm:
                continue
            href = htmlmod.unescape(hm.group(1))
            if not _is_cb_href(href):
                continue
            absu = urljoin(page_url or "https://apclassroom.collegeboard.org/", href)
            apd = apd_of(absu)
            if not apd:
                continue
            found.append(_item(apd, _title(body), absu, unit=unit_of(absu) or unit, course=course_of(absu) or course))
        for rx in (_MEDIA_ID, _ASYNC, _DATA_APD):
            for m in rx.finditer(html):
                apd = _apd(m.group(1))
                if apd:
                    found.append(_item(apd, "", "", unit=unit, course=course))

    page_apd = apd_of(page_url)
    if page_apd and all(x["apd"] != page_apd for x in found):
        found.insert(0, _item(page_apd, "", page_url, unit=unit, course=course))

    # dedupe, preserve order; prefer the first item that already has a real title
    out, seen = [], set()
    for it in found:
        a = it["apd"]
        if a in seen:
            # fill in a missing title if a later copy has one
            for prev in out:
                if prev["apd"] == a and prev["title"].startswith("AP Classroom video") and not it["title"].startswith("AP Classroom video"):
                    prev["title"] = it["title"]
                if prev["apd"] == a and not prev.get("unit") and it.get("unit"):
                    prev["unit"] = it["unit"]
                    prev["url"] = it["url"]
            continue
        seen.add(a)
        out.append(it)

    if page_apd:
        # current video first
        out.sort(key=lambda x: 0 if x["apd"] == page_apd else 1)
    return out


def safe_queue(videos) -> list[dict]:
    """Keep only well-formed AP Classroom video entries (for the in-window queue)."""
    out = []
    for v in videos or []:
        if not isinstance(v, dict):
            continue
        apd = _apd(v.get("apd"))
        url = (v.get("url") or "").strip()
        if not apd:
            apd = apd_of(url)
        if not apd:
            continue
        if url and not _is_cb_href(url):
            continue
        course = v.get("course") or course_of(url)
        unit = v.get("unit") or unit_of(url)
        item = _item(apd, _title(v.get("title") or ""), url, unit=unit, course=course)
        # final URL must itself be an AP Classroom link with this apd
        from . import core
        if not core.is_collegeboard_url(item["url"]) or apd_of(item["url"]) != apd:
            continue
        out.append(item)
    # unique
    seen, uniq = set(), []
    for it in out:
        if it["apd"] not in seen:
            seen.add(it["apd"]); uniq.append(it)
    return uniq


# ---------------- captions / safety / decide (pure) ----------------

def vtt_url_allowed(url) -> bool:
    """https://<allowlisted Wistia host>/... ending in .vtt (no userinfo, no custom port)."""
    try:
        p = urlsplit(str(url))
        host = (p.hostname or "").lower()
        return (p.scheme == "https" and host in VTT_HOSTS and p.port is None and not p.username
                and p.netloc.lower() == host and p.path.lower().endswith(".vtt"))
    except ValueError:
        return False



def _noop_progress(*a, **k):
    pass


def embed_url_allowed(url) -> bool:
    """Only https://fast.wistia.com/embed/medias/<hashedId>.json (no query, userinfo or port)."""
    try:
        p = urlsplit(str(url))
        return (p.scheme == "https" and p.hostname == "fast.wistia.com" and p.port is None
                and not p.username and p.netloc.lower() == "fast.wistia.com"
                and bool(re.fullmatch(r"/embed/medias/[A-Za-z0-9]{8,16}\.json", p.path))
                and not p.query and not p.fragment)
    except ValueError:
        return False


def embed_json_url(apd: str) -> str:
    if not _apd(apd):
        raise ValueError("invalid media id")
    return f"https://fast.wistia.com/embed/medias/{apd}.json"


def cues_from_text(text: str, duration: float | None = None) -> list[dict]:
    """Split a Wistia media.captions text blob into readable cues.

    These captions are untimed (a single string, often one sentence per line).
    When duration is known, times are spread evenly so the reader has a clock;
    they are not the original cue times.
    """
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    paras = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n|(?<=\.)\n", raw)]
    paras = [p for p in paras if p]
    if not paras and (text or "").strip():
        paras = [re.sub(r"\s+", " ", text).strip()]
    if not paras:
        return []
    n, dur = len(paras), (float(duration) if duration and duration > 0 else None)
    step = (dur / n) if dur else 1.0
    return [{"start": round(i * step, 3), "end": round((i + 1) * step, 3), "text": p} for i, p in enumerate(paras)]


def parse_embed_json(data: dict, apd: str | None = None) -> dict | None:
    """Pull title, duration, language and cues out of a Wistia embed JSON body.

    Uses media.captions (preferred: timed `cues`; otherwise the `text` blob).
    Returns None when there is no usable caption text. Does not look at media
    asset URLs (those are never downloaded).
    """
    if not isinstance(data, dict):
        return None
    media = data["media"] if isinstance(data.get("media"), dict) else data
    if apd:
        hid = media.get("hashedId") or media.get("hashed_id")
        if hid and _apd(str(hid)) and str(hid) != apd:
            return None
    caps = media.get("captions")
    if not isinstance(caps, list) or not caps:
        return None

    def is_en(c):
        lang = str(c.get("language") or c.get("label") or "").lower()
        return lang in ("en", "eng", "en-us", "en-gb", "english") or lang.startswith("en")

    usable = [c for c in caps if isinstance(c, dict) and (c.get("text") or c.get("cues"))]
    if not usable:
        return None
    chosen = next((c for c in usable if is_en(c)), usable[0])
    duration = media.get("duration")
    try:
        duration = float(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration = None
    if isinstance(chosen.get("cues"), list) and chosen["cues"]:
        cues = _ramsey.parse_cues(chosen["cues"])
    else:
        cues = _ramsey.parse_cues(cues_from_text(str(chosen.get("text") or ""), duration))
    if not cues:
        return None
    lang = str(chosen.get("language") or "en").lower()
    if lang.startswith("eng") or lang in ("en-us", "en-gb"):
        lang = "en"
    title = _title(media.get("name") or media.get("seoDescription") or "")
    return {"title": title, "duration": duration, "language": lang or "en",
            "cues": cues, "apd": apd or _apd(media.get("hashedId"))}


def fetch_embed_json(apd: str, opener=None) -> dict:
    """GET the allowlisted public Wistia embed JSON for this hashed id."""
    from . import server
    url = embed_json_url(apd)
    if not embed_url_allowed(url):
        raise ValueError("invalid media id")
    req = urllib.request.Request(url, headers={"User-Agent": "TranscriptStudio/1.0", "Accept": "application/json"})
    open_fn = opener or urllib.request.urlopen
    with open_fn(req, timeout=30) as r:
        final = getattr(r, "url", url) or url
        fu = urlsplit(str(final))
        final_clean = urlunsplit((fu.scheme, fu.netloc, fu.path, "", ""))
        if not embed_url_allowed(final_clean):
            raise RuntimeError("Caption request was redirected off the Wistia embed host.")
        raw = r.read(server.MAX_BODY + 1)
    if len(raw) > server.MAX_BODY:
        raise RuntimeError("Caption response was too large.")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise RuntimeError("Caption response was not JSON.")
    return data


class NoCaptions(RuntimeError):
    """The Wistia embed JSON had no usable captions; the audio window is the fallback."""


def transcript_from_embed(url: str, progress=_noop_progress, opener=None):
    """Instant path: public Wistia embed captions for the `apd` id in the link."""
    from . import core
    if not core.is_collegeboard_url(url):
        raise ValueError("That doesn't look like an AP Classroom link.")
    apd = apd_of(url)
    if not apd:
        raise NoCaptions("This link doesn't name a specific video (no apd=). Open it in the app to pick one.")
    progress("captions", None, "Looking for captions")
    try:
        data = fetch_embed_json(apd, opener=opener)
    except NoCaptions:
        raise
    except Exception as e:
        raise NoCaptions(f"Couldn't read captions for this video ({type(e).__name__}). "
                         "You can open it in the app and transcribe the audio instead.") from e
    parsed = parse_embed_json(data, apd=apd)
    if not parsed:
        raise NoCaptions("This video has no captions we can read. "
                         "You can open it in the app and transcribe the audio instead.")
    from . import server
    try:
        server.check_cues(parsed["cues"])
    except server.HTTPError as e:
        raise NoCaptions("This video's captions are too large to use.") from e
    title = parsed["title"] or "AP Classroom video"
    track = {"language": parsed["language"], "kind": "captions", "label": "English",
             "file": embed_json_url(apd), "cues": parsed["cues"]}
    t = captions_transcript(track, url, title, parsed.get("duration"))
    t.note = "Captions from the AP Classroom video's Wistia embed."
    if track.get("file"):
        t.note += f" Captions file: {_ramsey.strip_url(track['file'])}"
    return t

def wistia_caption_track(state: dict) -> tuple[dict | None, str]:
    """Turn an in-page Wistia VTT fetch into a caption track, or (None, reason).

    state["wistia_fetch"]: {file, ok, status, final_url, text, too_large, error}
    The page fetches a stripped, allowlisted .vtt URL; Python re-checks everything.
    """
    from . import server
    f = state.get("wistia_fetch") or {}
    want = _ramsey.strip_url(f.get("file"))
    if not want or not vtt_url_allowed(want):
        return None, "no_wistia_captions"
    if not f.get("ok") or f.get("error"):
        return None, "fetch_failed"
    if not vtt_url_allowed(f.get("final_url")) or _ramsey.strip_url(f.get("final_url")) != want:
        return None, "redirect_off_host"
    text = f.get("text")
    if f.get("too_large") or not isinstance(text, str) or len(text.encode("utf-8")) > server.MAX_BODY:
        return None, "too_large"
    cues = _ramsey.parse_vtt(text)
    try:
        server.check_cues(cues)
    except server.HTTPError:
        return None, "too_many_cues"
    lang = (f.get("language") or "en")
    if isinstance(lang, str) and lang.lower().startswith("eng"):
        lang = "en"
    return {"language": lang or "en", "kind": "captions", "label": f.get("label") or "",
            "file": want, "cues": cues}, "ok"


def media_safety(state: dict) -> tuple[bool | None, str]:
    """Capture is allowed only when DRM signals are explicitly absent.

    Same-origin URL sources are fine. Cross-origin URL and blob/MediaSource
    sources are allowed only with mediaKeys null, no EME request, and no
    'encrypted' event (all reported by the before_load hook). Wistia plays
    HLS via MediaSource (blob) and MP4 from its CDN (cross-origin URL); both
    are ordinary unencrypted streams, but we still fail closed on any DRM
    signal. Returns True / False / None (unknown -> drm_unknown).
    """
    kind = state.get("media_kind")
    flags = [state.get(k) for k in ("media_keys", "eme_requested", "encrypted_seen")]
    flags_ok = flags and all(v is False for v in flags)
    flags_unknown = any(v is None or not isinstance(v, bool) for v in flags)
    if state.get("wistia_drm") is True or state.get("drm") is True:
        return False, "drm"
    if kind == "url" and state.get("same_origin_media") is True:
        return True, "ok"
    if kind in ("url", "blob"):
        if flags_unknown:
            return None, "drm_unknown"
        if not flags_ok:
            return False, "drm"
        return True, "ok"
    return False, "unknown_player"


def early_ok(state: dict) -> bool:
    return state.get("early_hook") is True


def decide(state: dict) -> dict:
    """state (from DETECT_JS): has_media, playing, same_origin_media,
    cross_origin_players, drm, capture_stream, tracks, wistia_fetch, videos.
    Returns {"action": "captions"|"capture"|"stop", "reason", "message", ["track"]}."""
    wt, _ = wistia_caption_track(state)
    track = wt if wt and _ramsey.parse_cues(wt["cues"]) else _ramsey.pick_track(state.get("tracks") or [])
    if track and _ramsey.parse_cues(track["cues"]):
        return {"action": "captions", "reason": "captions", "message": MSG["captions"], "track": track}
    if not early_ok(state):
        return _stop("drm_unknown")
    if "drm" not in state or state["drm"] is None:
        return _stop("drm_unknown")
    if state["drm"]:
        return _stop("drm")
    # A cross-origin *iframe* player can't be inspected; in-page Wistia (custom
    # element / same-document video) is fine. Fail closed if the count is unknown.
    if "cross_origin_players" not in state or state["cross_origin_players"] is None:
        return _stop("cross_origin", "unknown_player")
    if state["cross_origin_players"]:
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
    cues = _ramsey.parse_cues(track["cues"])
    segs = [core.Segment(round(c["start"], 3), round(c["end"], 3), c["text"]) for c in _ramsey.merge_cues(cues)]
    cov = _ramsey.coverage(cues, duration)
    note = "Captions provided by the AP Classroom player in your signed-in session."
    if track.get("file"):
        note += f" Captions file: {_ramsey.strip_url(track['file'])}"
    if cov is not None and cov < 0.9:
        note += (f" Only about {cov:.0%} of the video had caption cues loaded; "
                 "let it play through and try again for the rest.")
    return core.Transcript(uuid.uuid4().hex[:12], SOURCE, url, title or "AP Classroom video",
                           METHOD_CAPTIONS, (track.get("language") or "en"), time.time(), segs, note=note)


# ---------------- bridge for the AP Classroom window ----------------

class Bridge:
    """The ONLY object exposed to the AP Classroom window's JS (pywebview js_api).

    post(path, body) -> dict talks to the local server; record(window_id, action)
    stores the last decision server-side (one-shot); on_job / on_stop update the
    main window. A multi-video queue lives on the Bridge so it survives in-window
    navigations from one AP Daily video to the next.
    """

    def __init__(self, post, record, on_job=lambda jid: None, on_stop=lambda d: None, window_id=None):
        self._post, self._record, self._on_job, self._on_stop = post, record, on_job, on_stop
        self._wid = window_id or uuid.uuid4().hex
        self._early = None
        self._queue: list[dict] = []
        self._qindex = 0
        self._qtotal = 0

    def collegeboard_early(self, report):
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

    def collegeboard_set_queue(self, videos):
        self._queue = safe_queue(videos)
        self._qindex = 0
        self._qtotal = len(self._queue)
        return {"ok": True, "total": self._qtotal}

    def collegeboard_pending(self):
        if 0 <= self._qindex < len(self._queue):
            return {"done": False, "video": self._queue[self._qindex],
                    "index": self._qindex + 1, "total": self._qtotal}
        return {"done": True, "total": self._qtotal}

    def collegeboard_advance(self):
        self._qindex += 1
        return self.collegeboard_pending()

    def collegeboard_decide(self, state):
        state = dict(state or {})
        for k in ("early_hook", "eme_requested", "encrypted_seen"):
            state.pop(k, None)
        if self._early is not None:
            state.update(early_hook=True, **self._early)
            if self._early["eme_requested"] or self._early["encrypted_seen"]:
                state["drm"] = True
        d = decide(state)
        self._record(self._wid, d["action"])
        if d["action"] == "captions":
            job = self._post("/api/collegeboard/captions",
                             {"track": d.pop("track"), "url": state.get("url", ""),
                              "title": state.get("title", ""), "duration": state.get("duration")})
            self._on_job(job["id"])
        elif d["action"] == "stop" and d["reason"] in NOTIFY_STOPS and not self._queue:
            # During a multi-video queue, the page skips and continues; no main-window stop.
            self._on_stop(d)
        return d

    def collegeboard_audio(self, b64, url, title):
        job = self._post("/api/collegeboard/audio",
                         {"data": b64, "url": url, "title": title, "window": self._wid})
        if "id" in job:
            self._on_job(job["id"])
        return job


# ---------------- page scripts ----------------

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
   try { const api = window.pywebview && window.pywebview.api; const f = api && api.collegeboard_early;
     if (typeof f === 'function') { send = f.bind(api); report(); return true; } } catch(e) {}
   return false;
 }
 if (!hook()) { window.addEventListener('pywebviewready', hook); const t = setInterval(function(){ if (hook()) clearInterval(t); }, 100); }
})();
"""


def before_load_js() -> str:
    return _BEFORE_LOAD_TMPL.replace("__NONCE__", EARLY_MARK)


CAPTURE_JS = (r"""
(function(){
 if (window.__tsCbCapture) return; window.__tsCbCapture = true;
 const bar = document.createElement('div');
 bar.id = 'tsBar';
 bar.style.cssText='position:fixed;z-index:2147483647;left:50%;top:12px;transform:translateX(-50%);background:#111827;color:#fff;font:13px system-ui;padding:10px 14px;border-radius:10px;box-shadow:0 6px 24px rgba(0,0,0,.3);display:flex;flex-wrap:wrap;gap:10px;align-items:center;max-width:min(920px,94vw);max-height:70vh;overflow:auto';
 bar.innerHTML='<span id="tsMsg">Sign in, open an AP Classroom video, press play, then press Start.</span>'
   +'<button id="tsGo" style="background:#2563eb;color:#fff;border:0;border-radius:6px;padding:6px 10px;cursor:pointer">Start</button>'
   +'<button id="tsAll" style="background:#1f2937;color:#fff;border:1px solid #4b5563;border-radius:6px;padding:6px 10px;cursor:pointer;display:none">Transcribe all</button>'
   +'<button id="tsStop" disabled style="background:#16a34a;color:#fff;border:0;border-radius:6px;padding:6px 10px;cursor:pointer;opacity:.5">Finish &amp; transcribe</button>'
   +'<div id="tsList" style="flex-basis:100%;display:none;max-height:240px;overflow:auto;margin:0"></div>';
 document.documentElement.appendChild(bar);
 const msg=t=>document.getElementById('tsMsg').textContent=t;
 let rec, chunks=[], videos=[], queueMode=false;

 function walkShadow(root, acc){
   if (!root) return acc;
   for (const el of root.querySelectorAll('video,audio')) acc.push(el);
   for (const el of root.querySelectorAll('*')) { if (el.shadowRoot) walkShadow(el.shadowRoot, acc); }
   return acc;
 }
 function media(){
   const all = walkShadow(document, []);
   return all.sort((a,b)=>(b.duration||0)-(a.duration||0))[0];
 }
 function crossOriginPlayers(){
   let n=0;
   for (const f of document.querySelectorAll('iframe')) {
     let same=false; try { same = !!(f.contentDocument && f.contentDocument.body); } catch(e) {}
     if (same) { walkShadow(f.contentDocument, []); continue; }
     const r=f.getBoundingClientRect(), allow=(f.getAttribute('allow')||'').toLowerCase();
     if (allow.includes('encrypted-media') || allow.includes('autoplay') || allow.includes('fullscreen') || f.allowFullscreen || (r.width>=200 && r.height>=110)) n++;
   }
   return n;
 }
 function sameOrigin(m){
   if (!m) return false; const src=m.currentSrc||m.src||'';
   if (!src || src.startsWith('blob:') || src.startsWith('mediasource:') || m.srcObject) return false;
   try { return new URL(src, location.href).origin === location.origin; } catch(e) { return false; }
 }
 function mediaKind(m){
   if (!m || m.srcObject) return null; const src=m.currentSrc||m.src||'';
   if (!src) return null;
   if (src.startsWith('blob:') || src.startsWith('mediasource:')) return 'blob';
   return 'url';
 }
 const VTT_CAP=__VTT_CAP__;
 const VTT_HOSTS=__VTT_HOSTS__;
 function vttAllowed(u){ try { const x=new URL(u, location.href);
   return x.protocol==='https:' && VTT_HOSTS.indexOf(x.hostname.toLowerCase())>=0 && !x.username && !x.port && x.pathname.toLowerCase().endsWith('.vtt'); } catch(e){ return false; } }
 function currentApd(){ try { return new URL(location.href).searchParams.get('apd')||''; } catch(e){ return ''; } }
 function apdOk(s){ return typeof s==='string' && /^[A-Za-z0-9]{8,16}$/.test(s); }
 function discover(){
   const out=[], seen={};
   function add(apd, title, href, unit){
     if (!apdOk(apd) || seen[apd]) return;
     seen[apd]=true;
     let url=href||'';
     try { if (url) url=new URL(url, location.href).href; } catch(e){ url=''; }
     try { if (url && !((new URL(url)).hostname.toLowerCase()==='apclassroom.collegeboard.org' || (new URL(url)).hostname.toLowerCase().endsWith('.apclassroom.collegeboard.org'))) url=''; } catch(e){ url=''; }
     if (!url){ const u=new URL(location.href); u.search=''; u.hash=''; u.searchParams.set('apd', apd); if (unit) u.searchParams.set('unit', unit); url=u.href; }
     out.push({apd, title:(title||'').replace(/\s+/g,' ').trim()||('AP Classroom video ('+apd+')'), url, unit:unit||null, course:null});
   }
   try { const u=new URL(location.href); add(u.searchParams.get('apd'), document.title, location.href, u.searchParams.get('unit')); } catch(e){}
   for (const a of document.querySelectorAll('a[href]')) {
     try { const u=new URL(a.getAttribute('href'), location.href); const apd=u.searchParams.get('apd');
       if (apd) add(apd, a.textContent, u.href, u.searchParams.get('unit')); } catch(e){}
   }
   for (const el of document.querySelectorAll('wistia-player[media-id], [data-apd], [data-media-id], [data-hashed-id], [class*="wistia_async_"]')) {
     const apd=el.getAttribute('media-id')||el.getAttribute('data-apd')||el.getAttribute('data-media-id')||el.getAttribute('data-hashed-id')||((el.className||'').match(/wistia_async_([A-Za-z0-9]{8,16})/)||[])[1];
     add(apd, el.getAttribute('aria-label')||el.getAttribute('title')||'', '', null);
   }
   return out;
 }
 function renderList(vs){
   const box=document.getElementById('tsList'); const all=document.getElementById('tsAll');
   videos=vs||[];
   if (videos.length<=1){ box.style.display='none'; all.style.display='none'; return; }
   box.style.display='block'; all.style.display='inline-block';
   box.innerHTML='<div style="opacity:.85;margin:4px 0 6px">'+videos.length+' videos on this page. Pick one and press Start, or transcribe all (in order).</div>';
   videos.forEach((v,i)=>{
     const id='tsV'+i;
     const lab=document.createElement('label');
     lab.style.cssText='display:block;padding:3px 0;cursor:pointer';
     const r=document.createElement('input'); r.type='radio'; r.name='tsVid'; r.id=id; r.value=String(i);
     if (i===0) r.checked=true;
     lab.appendChild(r);
     lab.appendChild(document.createTextNode(' '+(v.title||v.apd)));
     box.appendChild(lab);
   });
 }
 function selectedVideo(){
   if (videos.length<=1) return videos[0]||null;
   const r=document.querySelector('#tsList input[name=tsVid]:checked');
   const i=r?parseInt(r.value,10):0;
   return videos[i]||videos[0];
 }
 async function wistiaFetch(){
   // Prefer a caption file the player itself already referenced; otherwise the
   // well-known Wistia VTT URL for the current media id, allowlisted + no redirects.
   const ids=[];
   const apd=currentApd(); if (apdOk(apd)) ids.push(apd);
   for (const el of document.querySelectorAll('wistia-player[media-id]')) {
     const id=el.getAttribute('media-id'); if (apdOk(id) && ids.indexOf(id)<0) ids.push(id);
   }
   try { if (window.Wistia && typeof Wistia.api==='function') {
     const all = (Wistia.api && Wistia.api.all) ? Wistia.api.all() : [];
     (all||[]).forEach(v=>{ const id=v&&(v.hashedId||v._hashedId); if (apdOk(id)&&ids.indexOf(id)<0) ids.push(id); });
   } } catch(e){}
   const files=[];
   ids.forEach(id=>{ files.push('https://fast.wistia.com/embed/captions/'+id+'.vtt'); files.push('https://fast.wistia.com/embed/captions/'+id+'/eng.vtt'); });
   for (const raw of files){
     if (!vttAllowed(raw)) continue;
     let u; try { const a=new URL(raw); u=new URL(raw); u.search=''; u.hash='';
       if (u.host!==a.host || u.pathname!==a.pathname || !vttAllowed(u.href)) continue; u=u.href; } catch(e){ continue; }
     try {
       const r=await fetch(u,{credentials:'omit',redirect:'error'});
       const out={file:u, ok:r.ok, status:r.status, final_url:r.url, language:'en', label:'English'};
       if (!r.ok) continue;
       const len=parseInt(r.headers.get('content-length')||'', 10);
       if (len>VTT_CAP) { out.too_large=true; return out; }
       const text=await r.text();
       if (text.length>VTT_CAP) { out.too_large=true; return out; }
       out.text=text; return out;
     } catch(e) { /* try next */ }
   }
   return null;
 }
 async function tracks(m){
   if (!m || !m.textTracks) return [];
   const ts=[...m.textTracks].filter(t=>t.kind==='captions'||t.kind==='subtitles');
   ts.forEach(t=>{ if (t.mode==='disabled') t.mode='hidden'; });
   await new Promise(r=>setTimeout(r,2500));
   return ts.map(t=>({language:t.language,kind:t.kind,label:t.label,
     cues:[...(t.cues||[])].map(c=>({start:c.startTime,end:c.endTime,text:c.text||''}))}));
 }
 async function collectState(){
   const m=media();
   return {has_media:!!m, playing:!!(m&&!m.paused), same_origin_media:sameOrigin(m), media_kind:mediaKind(m),
     media_keys: m ? m.mediaKeys!=null : null, wistia_drm:false,
     wistia_fetch:await wistiaFetch(),
     cross_origin_players:crossOriginPlayers(), drm:!!(m&&m.mediaKeys),
     capture_stream:!!(m&&(m.captureStream||m.mozCaptureStream)), duration:m?m.duration:null,
     tracks:await tracks(m), url:location.href, title:document.title, videos:videos};
 }
 function startCapture(m, d){
   if (m.mediaKeys) { msg('This video is copy-protected. Nothing was recorded.'); return false; }
   let s; try { s=(m.captureStream||m.mozCaptureStream).call(m); } catch(e) { msg("This player doesn't allow its audio to be captured. Nothing was recorded."); return false; }
   const a=new MediaStream(s.getAudioTracks());
   if(!a.getAudioTracks().length){ msg('Press play on the video first, then press Start.'); return false; }
   rec=new MediaRecorder(a,{mimeType:'audio/webm'}); chunks=[];
   rec.ondataavailable=e=>e.data.size&&chunks.push(e.data);
   rec.onstop=()=>{const b=new Blob(chunks,{type:'audio/webm'});const r=new FileReader();
     r.onload=()=>pywebview.api.collegeboard_audio(r.result.split(',')[1],location.href,document.title);
     r.readAsDataURL(b); msg('Sent to Transcript Studio.'); afterOne();};
   rec.start(5000);
   const st=document.getElementById('tsStop'); st.disabled=false; st.style.opacity=1;
   if (queueMode){
     // auto-finish when the video ends
     const onEnd=()=>{ try{ if(rec&&rec.state!=='inactive') rec.stop(); }catch(e){} m.removeEventListener('ended', onEnd); };
     m.addEventListener('ended', onEnd);
   }
   return true;
 }
 async function afterOne(){
   if (!queueMode) return;
   const nxt = await pywebview.api.collegeboard_advance();
   if (!nxt || nxt.done){ msg('All videos in the list have been sent to Transcript Studio.'); queueMode=false; return; }
   msg('Next ('+nxt.index+' of '+nxt.total+'): '+(nxt.video.title||nxt.video.apd)+'…');
   try { location.href = nxt.video.url; } catch(e){ msg('Could not open the next video.'); }
 }
 async function runDecide(autoplay){
   msg('Checking the video player…');
   const m=media();
   if (autoplay && m && m.paused) { try { await m.play(); } catch(e){} }
   const state=await collectState();
   // refresh playing after optional autoplay
   const m2=media();
   state.playing=!!(m2&&!m2.paused);
   state.has_media=!!m2;
   const d=await pywebview.api.collegeboard_decide(state);
   msg(d.message);
   if (d.action==='captions'){ afterOne(); return; }
   if (d.action!=='capture'){
     if (queueMode){ msg((d.message||'Skipped.')+' Moving to the next video…'); afterOne(); }
     return;
   }
   startCapture(m2||m, d);
 }
 document.getElementById('tsGo').onclick=async()=>{
   const sel=selectedVideo();
   if (sel && sel.url && sel.apd && sel.apd!==currentApd()){
     // Open the chosen video, then the user (or a pending queue) presses Start.
     try { location.href = sel.url; } catch(e){ msg('Could not open that video.'); }
     return;
   }
   await runDecide(false);
 };
 document.getElementById('tsAll').onclick=async()=>{
   if (!videos.length) return;
   const q=await pywebview.api.collegeboard_set_queue(videos);
   if (!q || !q.total){ msg('No videos in the list could be opened.'); return; }
   queueMode=true;
   const pend=await pywebview.api.collegeboard_pending();
   if (!pend || pend.done) return;
   msg('Transcribing '+pend.index+' of '+pend.total+': '+(pend.video.title||pend.video.apd));
   if (pend.video.apd && pend.video.apd!==currentApd() && pend.video.url){
     try { location.href = pend.video.url; } catch(e){}
     return;
   }
   await runDecide(true);
 };
 document.getElementById('tsStop').onclick=()=>{ if(rec&&rec.state!=='inactive') rec.stop(); };

 // First paint: discover videos. If a multi-video queue is already running
 // (we just navigated to the next one), continue it automatically.
 (async function boot(){
   try { renderList(discover()); } catch(e){ }
   let pend=null;
   try { pend=await pywebview.api.collegeboard_pending(); } catch(e){ return; }
   if (!pend || pend.done || !pend.video) return;
   queueMode=true;
   msg('Transcribing '+pend.index+' of '+pend.total+': '+(pend.video.title||pend.video.apd));
   // Give the Wistia player a moment to mount, then go.
   let n=0;
   (function wait(){
     n++;
     if (media() || n>40) runDecide(true);
     else setTimeout(wait, 500);
   })();
 })();
})();
""").replace("__VTT_CAP__", str(VTT_CAP)).replace("__VTT_HOSTS__", repr(list(VTT_HOSTS)))
