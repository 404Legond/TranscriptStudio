"""JW Player caption path + blob-source safety rule. ALL fixtures are SYNTHETIC: the track list is shaped
like jwplayer().getPlaylistItem().tracks and the VTT text is invented; nothing here is Ramsey content."""
import itertools
import pytest
from transcriber import ramsey as r, server

CDN = "https://cdn.ramseysolutions.net/synthetic/vtt/"
ENG = {"file": CDN + "SYN_L01_ENG.vtt", "kind": "captions", "label": "ENG", "language": "", "default": True}
SPA = {"file": CDN + "SYN_L01_SPA.vtt", "kind": "captions", "label": "SPA", "language": "", "default": False}
THUMBS = {"file": CDN + "thumbs.vtt", "kind": "thumbnails", "label": "", "language": "", "default": False}
VTT_ENG = "WEBVTT\n\n1\n00:00:01.000 --> 00:00:03.000\n[synthetic] Hello\n\n2\n00:00:03.500 --> 00:00:05.000 align:start\n[synthetic] world\n"
VTT_SPA = "WEBVTT\n\n00:01.000 --> 00:03.000\n[sintético] Hola\n"

SAFE_URL = dict(has_media=True, playing=True, cross_origin_players=0, drm=False, capture_stream=True,
                media_kind="url", same_origin_media=True, early_hook=True, tracks=[])


def fetched(t, text, **k):
    u = r.strip_url(t["file"])   # the page fetches without ?query / #fragment
    return {"file": u, "ok": True, "status": 200, "final_url": u, "text": text, **k}


def st(**k): return {**SAFE_URL, **k}


# ---- parsing / allowlist ----
def test_parse_vtt():
    cues = r.parse_vtt("\ufeffWEBVTT\n\nNOTE x\n\n" + VTT_ENG + "\nbad --> line\nnope\n")
    assert cues == [{"start": 1.0, "end": 3.0, "text": "[synthetic] Hello"}, {"start": 3.5, "end": 5.0, "text": "[synthetic] world"}]


@pytest.mark.parametrize("url", [
    "http://cdn.ramseysolutions.net/a.vtt", "https://evil.example/a.vtt", "https://cdn.ramseysolutions.net.evil.io/a.vtt",
    "https://cdn.ramseysolutions.net/a.mp4", "https://cdn.ramseysolutions.net:8443/a.vtt",
    "https://user@cdn.ramseysolutions.net/a.vtt", "https://streaming.ramseysolutions.net/a.vtt", "", None, "javascript:alert(1)//.vtt"])
def test_allowlist_rejects(url):
    assert not r.vtt_url_allowed(url)


def test_allowlist_accepts():
    assert r.vtt_url_allowed(ENG["file"]) and r.vtt_url_allowed(CDN + "X.VTT?v=1")


def test_js_mirrors_allowlist_and_fetch_rules():
    js = r.CAPTURE_JS
    for needle in ("protocol==='https:'", "cdn.ramseysolutions.net", ".endsWith('.vtt')", "credentials:'omit'",
                   "redirect:'error'", "VTT_CAP=" + str(server.MAX_BODY)):
        assert needle in js
    assert "headers:" not in js.split("async function jwFetch")[1].split("async function tracks")[0]
    assert r.VTT_CAP == server.MAX_BODY


# ---- language choice ----
def test_language_preference_and_english_fallback():
    assert r.jw_pick([ENG, SPA], "es-MX")["label"] == "SPA"
    assert r.jw_pick([SPA, ENG], "en-US")["label"] == "ENG"
    assert r.jw_pick([SPA, ENG], "fr-FR")["label"] == "ENG"
    assert r.jw_pick([SPA, ENG], None)["label"] == "ENG"
    assert r.jw_pick([SPA], "fr")["label"] == "SPA"


def test_non_caption_kinds_and_bad_urls_ignored():
    assert r.jw_pick([THUMBS], "en") is None
    assert r.jw_pick([{**ENG, "kind": "chapters"}], "en") is None
    assert r.jw_pick([{**ENG, "file": "https://evil.example/x.vtt"}, SPA], "en")["label"] == "SPA"


# ---- caption path through decide() ----
def test_jw_captions_win():
    d = r.decide(st(jw_tracks=[ENG, SPA], pref_lang="en-US", jw_fetch=fetched(ENG, VTT_ENG)))
    assert d["action"] == "captions" and d["track"]["kind"] == "captions" and d["track"]["cues"][0]["text"].startswith("[synthetic]")
    assert r.pick_track([d["track"]]) is not None


@pytest.mark.parametrize("fetch,reason", [
    ({"ok": False, "error": "TypeError"}, "fetch_failed"),                 # CORS / network failure
    ({"ok": False, "status": 403}, "fetch_failed"),
    ({"ok": True, "final_url": "https://evil.example/x.vtt", "text": VTT_ENG}, "redirect_off_host"),
    ({"ok": True, "too_large": True}, "too_large"),
    ({"ok": True, "text": "x" * (server.MAX_BODY + 1)}, "too_large"),
])
def test_fetch_problems_fall_through(fetch, reason):
    f = {"file": ENG["file"], "final_url": ENG["file"], **fetch}
    s = st(jw_tracks=[ENG], pref_lang="en", jw_fetch=f)
    assert r.jw_caption_track(s) == (None, reason)
    assert r.decide(s)["action"] == "capture"                             # then whisper, because the source is safe
    assert r.decide({**s, "same_origin_media": False})["action"] == "stop"  # or a plain stop


def test_no_captions_track_falls_through():
    s = st(jw_tracks=[THUMBS], jw_fetch=None)
    assert r.jw_caption_track(s) == (None, "no_jw_captions") and r.decide(s)["action"] == "capture"


def test_cue_caps_enforced(monkeypatch):
    monkeypatch.setattr(server, "MAX_CUES", 1)
    s = st(jw_tracks=[ENG], jw_fetch=fetched(ENG, VTT_ENG))
    assert r.jw_caption_track(s) == (None, "too_many_cues")
    monkeypatch.setattr(server, "MAX_CUES", 20000); monkeypatch.setattr(server, "MAX_TEXT_CHARS", 5)
    assert r.jw_caption_track(s) == (None, "too_many_cues")


# ---- blob source rule: every combination ----
FLAGS = ("media_keys", "eme_requested", "encrypted_seen", "jw_drm")


@pytest.mark.parametrize("vals", list(itertools.product([False, True, None], repeat=4)))
def test_blob_capture_only_when_all_drm_signals_false(vals):
    s = st(media_kind="blob", same_origin_media=False, early_hook=True, **dict(zip(FLAGS, vals)))
    d = r.decide(s)
    if all(v is False for v in vals):
        assert d["action"] == "capture"
    elif any(v is None for v in vals):
        assert d["action"] == "stop" and d["reason"] == "drm_unknown"
    else:
        assert d["action"] == "stop" and d["reason"] == "drm"


@pytest.mark.parametrize("missing", FLAGS)
def test_blob_missing_flag_is_unknown(missing):
    s = st(media_kind="blob", early_hook=True, **{k: False for k in FLAGS}); del s[missing]
    assert r.decide(s)["reason"] == "drm_unknown"


def test_blob_is_never_same_origin_in_js():
    js = r.CAPTURE_JS
    assert "media_kind:mediaKind(m)" in js and "return 'blob'" in js
    so = js.split("function sameOrigin(m)")[1].split("}\n")[0]
    assert "startsWith('blob:')" in so and "return false" in so


@pytest.mark.parametrize("kind", [None, "empty", "srcobject"])
def test_unknown_media_kind_stops(kind):
    assert r.decide(st(media_kind=kind))["reason"] == "unknown_player"



# ---- early-hook marker ----
ALL_FALSE = {k: False for k in FLAGS}


@pytest.mark.parametrize("hook", [None, False, "true", 1])
def test_no_early_marker_is_drm_unknown(hook):
    s = st(media_kind="blob", same_origin_media=False, **ALL_FALSE)
    s.pop("early_hook", None)
    if hook is not None: s["early_hook"] = hook
    assert r.decide(s)["reason"] == "drm_unknown"


def test_early_marker_and_all_false_allows_capture():
    assert r.decide(st(media_kind="blob", same_origin_media=False, early_hook=True, **ALL_FALSE))["action"] == "capture"


def test_url_path_without_early_hook_is_drm_unknown():
    s = st(); del s["early_hook"]
    assert r.decide(s)["reason"] == "drm_unknown"
    assert r.decide(st(early_hook="true"))["reason"] == "drm_unknown"

# ---- content-length guard ----
def test_content_length_checked_before_reading_body():
    f = r.CAPTURE_JS.split("async function jwFetch")[1].split("async function tracks")[0]
    assert f.index("content-length") < f.index("r.text()") and "len>VTT_CAP" in f


def test_content_length_too_large_falls_through():
    s = st(jw_tracks=[ENG], jw_fetch={"file": ENG["file"], "ok": True, "status": 200, "final_url": ENG["file"], "too_large": True})
    assert r.jw_caption_track(s) == (None, "too_large") and r.decide(s)["action"] == "capture"


# ---- stored URL has no query/fragment ----
def test_stored_vtt_url_stripped():
    signed = {**ENG, "file": ENG["file"] + "?Policy=SYN&Signature=SYN#t=1"}
    s = st(jw_tracks=[signed], jw_fetch=fetched(signed, VTT_ENG))
    d = r.decide(s)
    assert d["action"] == "captions" and d["track"]["file"] == ENG["file"]
    t = r.captions_transcript(d["track"], "https://www.ramseyclassroom.com/x", "T")
    assert "Signature" not in t.note and "?" not in t.note.split("Captions file:")[1] and ENG["file"] in t.note
    assert "Signature" not in str(d["track"])



# ---- nonce'd before_load closure + bridge ----
class _Fake:
    def __init__(self): self.posts = []
    def post(self, path, body): self.posts.append(path); return {"id": "j"}


def _bridge():
    f = _Fake(); return f, r.Bridge(f.post, lambda w, a: None, window_id="w")


BLOB_PAGE = dict(has_media=True, playing=True, cross_origin_players=0, drm=False, capture_stream=True,
                 media_kind="blob", same_origin_media=False, media_keys=False, jw_drm=False, tracks=[])


def test_correct_nonce_all_false_allows_capture():
    _, b = _bridge()
    assert b.ramsey_early({"nonce": r.EARLY_MARK, "eme_requested": False, "encrypted_seen": False}) is True
    assert b.ramsey_decide(dict(BLOB_PAGE))["action"] == "capture"
    assert b.ramsey_decide({**BLOB_PAGE, "media_kind": "url", "same_origin_media": True})["action"] == "capture"


@pytest.mark.parametrize("page_extra", [
    {}, {"early_hook": True, "eme_requested": False, "encrypted_seen": False},
    {"__tsEarly": True}, {"early_hook": r.EARLY_MARK}])
def test_page_cannot_vouch_for_itself(page_extra):
    _, b = _bridge()
    for kind in ("blob", "url"):
        d = b.ramsey_decide({**BLOB_PAGE, "media_kind": kind, "same_origin_media": kind == "url", **page_extra})
        assert d["reason"] == "drm_unknown"


@pytest.mark.parametrize("bad", [{"nonce": "0" * 32}, {"nonce": None}, {}, "x", None, {"nonce": r.EARLY_MARK[:-1]}])
def test_wrong_nonce_rejected(bad):
    _, b = _bridge()
    assert b.ramsey_early(bad if not isinstance(bad, dict) else {**bad, "eme_requested": False, "encrypted_seen": False}) is False
    assert b.ramsey_decide(dict(BLOB_PAGE))["reason"] == "drm_unknown"


def test_true_flags_stick_and_stop():
    _, b = _bridge()
    b.ramsey_early({"nonce": r.EARLY_MARK, "eme_requested": True, "encrypted_seen": False})
    b.ramsey_early({"nonce": r.EARLY_MARK, "eme_requested": False, "encrypted_seen": False})
    assert b.ramsey_decide(dict(BLOB_PAGE))["reason"] == "drm"


def test_nonce_never_on_window_and_wrapper_locked():
    js = r.before_load_js()
    assert r.EARLY_MARK in js and r.EARLY_MARK not in r.CAPTURE_JS
    assert "window[" not in js and "window.__ts" not in js and "defineProperty(window" not in js
    for line in js.splitlines():
        if r.EARLY_MARK in line:
            assert line.strip() == f"const N = '{r.EARLY_MARK}'; let eme = false, enc = false, send = null;"
    assert "writable: false, configurable: false" in js and "defineProperty(navigator, 'requestMediaKeySystemAccess'" in js
    assert "__tsEme" not in r.CAPTURE_JS and "__tsEnc" not in r.CAPTURE_JS and "__tsDrm" not in r.CAPTURE_JS
    main = open(r.__file__.replace("ramsey.py", "main.py")).read()
    assert "before_load += lambda: self.rwin.evaluate_js(ramsey.before_load_js())" in main


def test_nonce_is_per_launch_random():
    import importlib, sys
    first = r.EARLY_MARK
    mod = importlib.reload(r)
    try:
        assert len(mod.EARLY_MARK) == 32 and mod.EARLY_MARK != first
    finally:
        pass



# ---- lead's live findings (synthetic shapes) ----
import json, shutil, subprocess

# Same line shapes as the live player: cue settings after the timestamp, a punctuation/zero-width-only cue,
# speaker prefixes. The words are invented.
VTT_LIVE_SHAPES = (
    "WEBVTT\n\n"
    "1\n00:00:00.500 --> 00:00:02.000 align:middle line:90% position:50% size:80%\nNATHAN: [synthetic] Welcome back.\n\n"
    "2\n00:00:02.000 --> 00:00:02.400 line:84%\n/ \u2060\n\n"
    "3\n00:00:02.400 --> 00:00:04.000 align:start position:10%\nRACHEL: [synthetic] Let's begin.\n\n"
    "4\n00:00:04.000 --> 00:00:04.500\n\u200b \u2060 .,-\n"
)


def test_parse_vtt_live_shapes():
    cues = r.parse_vtt(VTT_LIVE_SHAPES)
    assert [c["text"] for c in cues] == ["NATHAN: [synthetic] Welcome back.", "RACHEL: [synthetic] Let's begin."]
    assert cues[0]["start"] == 0.5 and cues[0]["end"] == 2.0 and "align" not in json.dumps(cues)


def test_slim_tracks_drop_data_arrays():
    fat = [{**ENG, "data": [{"x": i} for i in range(5000)], "sideloaded": True, "default": True},
           {"kind": "captions", "label": 7, "file": None, "data": [1]}, "junk"]
    slim = r.slim_jw_tracks(fat)
    assert slim == [{"kind": "captions", "label": "ENG", "file": ENG["file"]}, {"kind": "captions", "label": "", "file": ""}]
    f = _Fake(); b = r.Bridge(f.post, lambda w, a: None)
    b.ramsey_early({"nonce": r.EARLY_MARK, "eme_requested": False, "encrypted_seen": False})
    d = b.ramsey_decide({**SAFE_URL, "jw_tracks": fat, "jw_fetch": fetched(ENG, VTT_ENG)})
    assert d["action"] == "captions" and "data" not in json.dumps(d)
    js = r.CAPTURE_JS.split("function jwTracks()")[1].split("function jwDrmState")[0]
    assert "kind:String(t.kind" in js and "label:String(t.label" in js and "data" not in js.replace("// only kind/label/file: JW tracks also hold huge 'data' arrays", "")


@pytest.mark.parametrize("label,lang", [("English", "en"), ("ENGLISH", "en"), ("english", "en"), ("Spanish", "es"),
                                        ("SPANISH", "es"), ("Español", "es"), ("ENG", "en"), ("SPA", "es"), ("French", ""), ("", "")])
def test_label_to_language(label, lang):
    assert r.label_language(label) == lang


def test_spanish_label_track_gets_es():
    sp = {"kind": "captions", "label": "Spanish", "file": CDN + "SYN_SPA.vtt"}
    en = {"kind": "captions", "label": "English", "file": CDN + "SYN_ENG.vtt"}
    assert r.jw_pick([en, sp], "es-ES")["label"] == "Spanish" and r.jw_pick([sp, en], "de")["label"] == "English"
    t, why = r.jw_caption_track(st(jw_tracks=[en, sp], pref_lang="es", jw_fetch=fetched(sp, VTT_SPA)))
    assert why == "ok" and t["language"] == "es"


def test_fetch_uses_stripped_url_and_omits_credentials():
    signed = {**ENG, "file": ENG["file"] + "?Policy=SYN#t=1"}
    # page fetched the unstripped URL -> not accepted
    raw = {"file": signed["file"], "ok": True, "status": 200, "final_url": signed["file"], "text": VTT_ENG}
    assert r.jw_caption_track(st(jw_tracks=[signed], jw_fetch=raw)) == (None, "not_fetched")
    assert r.jw_caption_track(st(jw_tracks=[signed], jw_fetch=fetched(signed, VTT_ENG)))[1] == "ok"
    f = r.CAPTURE_JS.split("async function jwFetch")[1].split("async function tracks")[0]
    assert "credentials:'omit'" in f and "credentials:'include'" not in f
    assert "u.search=''" in f and "u.hash=''" in f and "u.host!==a.host || u.pathname!==a.pathname" in f


def _run_js_drm(setup: str):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    fn = "function jwDrmState()" + r.CAPTURE_JS.split("function jwDrmState()")[1].split("\n function jwPick")[0]
    prog = "const window = globalThis;\n" + setup + "\n" + fn + "\nprocess.stdout.write(JSON.stringify(jwDrmState()));"
    out = subprocess.run([node, "-e", prog], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.mark.parametrize("setup,expected", [
    ("", None),                                                                                  # no jwplayer
    ("globalThis.jwplayer = 5;", None),                                                          # not a function
    ("globalThis.jwplayer = () => ({getConfig(){ throw new Error('x'); }});", None),             # getConfig throws
    ("globalThis.jwplayer = () => ({getConfig(){ return null; }});", None),                      # non-object
    ("globalThis.jwplayer = () => ({getConfig(){ return [1]; }});", None),                       # array, not plain
    ("globalThis.jwplayer = () => ({getConfig(){ return 'cfg'; }});", None),
    ("globalThis.jwplayer = () => ({getConfig(){ return {drm: null, key: 'SYN'}; }});", False),  # drm null, key ignored
    ("globalThis.jwplayer = () => ({getConfig(){ return {}; }});", False),                       # drm absent
    ("globalThis.jwplayer = () => ({getConfig(){ return {drm: {widevine: {}}}; }});", True),
    ("globalThis.jwplayer = () => ({getConfig(){ return {}; }, getPlaylistItem(){ return {drm: {fairplay: {}}}; }});", True),
    ("globalThis.jwplayer = () => ({getConfig(){ return {}; }, getPlaylistItem(){ return {drm: null}; }});", False),
    ("globalThis.jwplayer = () => ({getConfig(){ return {}; }, getPlaylistItem(){ return 7; }});", None),
    ("globalThis.jwplayer = () => ({getConfig(){ return {}; }, getPlaylistItem(){ throw new Error('x'); }});", None),
])
def test_jw_drm_state_js(setup, expected):
    assert _run_js_drm(setup) is expected


@pytest.mark.parametrize("jw", [None, True])
def test_blob_jw_drm_must_be_exactly_false(jw):
    s = st(media_kind="blob", same_origin_media=False, early_hook=True, media_keys=False, eme_requested=False,
           encrypted_seen=False, jw_drm=jw)
    assert r.decide(s)["reason"] == ("drm_unknown" if jw is None else "drm")
    assert r.decide({**s, "jw_drm": False})["action"] == "capture"
