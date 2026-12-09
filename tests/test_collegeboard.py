"""College Board adapter: embed-JSON captions, video-list parsing, decide/DRM, server paths."""
import base64, io, json, urllib.request
from pathlib import Path
from transcriber import collegeboard as cb, core, ramsey as r, server

FIX = Path(__file__).parent / "fixtures"
EXAMPLE = "https://apclassroom.collegeboard.org/30/home?apd=xgp6tmvhlm&unit=2"
SYN = "Hello from a fixture."


def _embed():
    return json.loads((FIX / "wistia_embed_captions.json").read_text("utf-8"))


def _cues_embed():
    return json.loads((FIX / "wistia_embed_cues.json").read_text("utf-8"))


# ---- URL / embed allowlist ----

def test_embed_url_allowed():
    assert cb.embed_url_allowed("https://fast.wistia.com/embed/medias/xgp6tmvhlm.json")
    assert cb.embed_json_url("xgp6tmvhlm") == "https://fast.wistia.com/embed/medias/xgp6tmvhlm.json"
    for bad in ("http://fast.wistia.com/embed/medias/xgp6tmvhlm.json",
                "https://fast.wistia.com/embed/medias/xgp6tmvhlm.json?x=1",
                "https://fast.wistia.com/embed/medias/xgp6tmvhlm.vtt",
                "https://evil.fast.wistia.com/embed/medias/xgp6tmvhlm.json",
                "https://fast.wistia.com.evil.io/embed/medias/xgp6tmvhlm.json",
                "https://user@fast.wistia.com/embed/medias/xgp6tmvhlm.json",
                "https://fast.wistia.com:8443/embed/medias/xgp6tmvhlm.json",
                "https://fast.wistia.com/embed/medias/../xgp6tmvhlm.json",
                "https://fast.wistia.com/embed/medias/short.json",
                "https://embed-ssl.wistia.com/embed/medias/xgp6tmvhlm.json"):
        assert not cb.embed_url_allowed(bad), bad


def test_apd_rejects_junk():
    assert cb.apd_of(EXAMPLE) == "xgp6tmvhlm"
    assert cb.apd_of("https://apclassroom.collegeboard.org/30/home?apd=short") is None
    assert cb.apd_of("https://apclassroom.collegeboard.org/30/home?apd=not_valid!") is None
    assert cb.apd_of("https://apclassroom.collegeboard.org/30/home") is None


# ---- parse embed JSON (instant captions) ----

def test_parse_embed_text_blob():
    p = cb.parse_embed_json(_embed(), apd="xgp6tmvhlm")
    assert p and p["title"] == "Fixture: Unit 2 Daily Video 1" and p["language"] == "en"
    assert p["duration"] == 60.0
    texts = [c["text"] for c in p["cues"]]
    assert "Welcome to the fixture lesson." in texts[0] or texts[0].startswith("Welcome")
    assert any("placeholder prose" in c["text"] for c in p["cues"])
    assert p["cues"][0]["start"] == 0 and p["cues"][-1]["end"] == 60.0


def test_parse_embed_timed_cues_drops_empty():
    p = cb.parse_embed_json(_cues_embed(), apd="abcdefghij")
    assert [c["text"] for c in p["cues"]] == ["Hello from a fixture.", "A second timed cue."]
    assert p["cues"][0]["end"] == 2.5


def test_parse_embed_rejects_hashed_id_mismatch_and_empty():
    assert cb.parse_embed_json(_embed(), apd="abcdefghij") is None
    assert cb.parse_embed_json({"media": {"hashedId": "xgp6tmvhlm", "captions": []}}) is None
    assert cb.parse_embed_json({"media": {"hashedId": "xgp6tmvhlm", "captions": [{"language": "eng"}]}}) is None
    assert cb.parse_embed_json("nope") is None


def test_cues_from_text_splits_and_spreads():
    cues = cb.cues_from_text("One sentence.\nTwo sentence.\n\nThird.", duration=9)
    assert [c["text"] for c in cues] == ["One sentence.", "Two sentence.", "Third."]
    assert cues[0]["start"] == 0 and cues[-1]["end"] == 9


def test_transcript_from_embed_uses_opener_not_network():
    called = []

    class Resp(io.BytesIO):
        def __init__(self, body, url):
            super().__init__(body); self.url = url; self.status = 200
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def opener(req, timeout=30):
        called.append(req.full_url)
        body = (FIX / "wistia_embed_captions.json").read_bytes()
        return Resp(body, req.full_url)

    t = cb.transcript_from_embed(EXAMPLE, opener=opener)
    assert called == ["https://fast.wistia.com/embed/medias/xgp6tmvhlm.json"]
    assert (t.source, t.method) in cb.ALLOWED and t.method == "captions" and t.engine is None
    assert t.source == "collegeboard" and "Fixture: Unit 2" in t.title
    assert t.segments and any("placeholder prose" in s.text for s in t.segments)
    assert "Wistia embed" in t.note
    # history keeps apd+unit
    assert "apd=xgp6tmvhlm" in core.clean_url(t.url) and "unit=2" in core.clean_url(t.url)


def test_transcript_from_embed_no_apd_and_no_captions():
    import pytest
    with pytest.raises(cb.NoCaptions):
        cb.transcript_from_embed("https://apclassroom.collegeboard.org/30/home?unit=2")
    class Resp(io.BytesIO):
        def __init__(self):
            super().__init__(b'{"media":{"hashedId":"xgp6tmvhlm","captions":[]}}')
            self.url = "https://fast.wistia.com/embed/medias/xgp6tmvhlm.json"
        def __enter__(self): return self
        def __exit__(self, *a): pass
    with pytest.raises(cb.NoCaptions):
        cb.transcript_from_embed(EXAMPLE, opener=lambda *a, **k: Resp())


def test_fetch_rejects_redirect_off_host():
    import pytest
    class Resp(io.BytesIO):
        def __init__(self):
            super().__init__(b'{}')
            self.url = "https://evil.example/stolen.json"
        def __enter__(self): return self
        def __exit__(self, *a): pass
    with pytest.raises(RuntimeError, match="redirected"):
        cb.fetch_embed_json("xgp6tmvhlm", opener=lambda *a, **k: Resp())


# ---- video list from fixtures ----

def test_parse_video_list_html():
    html = (FIX / "apclassroom_unit_home.html").read_text("utf-8")
    items = cb.parse_video_list(html=html, page_url=EXAMPLE)
    apds = [i["apd"] for i in items]
    assert apds[0] == "xgp6tmvhlm"  # current page video first
    assert "abcdefghij" in apds and "klmnopqrst" in apds and "newvideoid1" in apds
    assert "zzzzzzzzzz" not in apds  # lookalike host dropped
    titles = {i["apd"]: i["title"] for i in items}
    assert "Intelligence and Achievement" in titles["xgp6tmvhlm"]
    assert all(i["url"].startswith("https://apclassroom.collegeboard.org/") for i in items)
    assert all("evil" not in i["url"] for i in items)


def test_parse_video_list_json():
    data = json.loads((FIX / "apclassroom_videos.json").read_text("utf-8"))
    items = cb.parse_video_list(data=data, page_url="https://apclassroom.collegeboard.org/30/home?unit=2")
    apds = [i["apd"] for i in items]
    assert apds == ["xgp6tmvhlm", "abcdefghij", "klmnopqrst"] or set(apds) == {"xgp6tmvhlm", "abcdefghij", "klmnopqrst"}
    assert any("Daily Video 1" in i["title"] and i["apd"] == "xgp6tmvhlm" for i in items)
    # assessment resource is not a video
    assert all("Not a video" not in i["title"] for i in items)


def test_safe_queue_drops_foreign_urls():
    q = cb.safe_queue([
        {"apd": "xgp6tmvhlm", "title": "A", "url": EXAMPLE, "unit": "2", "course": "30"},
        {"apd": "abcdefghij", "title": "Evil", "url": "https://evil.example/?apd=abcdefghij"},
        {"apd": "nope!", "title": "bad id", "url": EXAMPLE},
        "not a dict",
    ])
    assert [i["apd"] for i in q] == ["xgp6tmvhlm"]


# ---- decide / DRM (fail closed); audio is the fallback ----

def _safe(**k):
    s = dict(has_media=True, playing=True, same_origin_media=False, media_kind="blob",
             media_keys=False, eme_requested=False, encrypted_seen=False, wistia_drm=False,
             cross_origin_players=0, drm=False, capture_stream=True, duration=10,
             tracks=[], url=EXAMPLE, title="T", early_hook=True)
    s.update(k)
    return s


def test_decide_captions_beat_capture():
    d = cb.decide(_safe(tracks=[{"language": "en", "kind": "captions",
                                 "cues": [{"start": 0, "end": 1, "text": SYN}]}]))
    assert d["action"] == "captions" and d["track"]["cues"]


def test_decide_capture_when_safe_no_captions():
    assert cb.decide(_safe())["action"] == "capture"


def test_decide_cross_origin_cdn_url_ok_without_drm():
    # Wistia MP4 is a cross-origin URL; allowed only when DRM flags are explicitly false.
    d = cb.decide(_safe(media_kind="url", same_origin_media=False))
    assert d["action"] == "capture"


def test_decide_fails_closed_on_drm_and_unknown():
    assert cb.decide(_safe(drm=True))["reason"] == "drm"
    assert cb.decide(_safe(media_keys=True, drm=False))["reason"] == "drm"
    assert cb.decide(_safe(early_hook=False))["reason"] == "drm_unknown"
    s = _safe(); s["drm"] = None
    assert cb.decide(s)["reason"] == "drm_unknown"
    s = _safe(); del s["early_hook"]
    assert cb.decide(s)["reason"] == "drm_unknown"
    assert cb.decide(_safe(cross_origin_players=1))["reason"] == "unknown_player"
    assert cb.decide(_safe(has_media=False))["reason"] == "no_media"
    assert cb.decide(_safe(capture_stream=False))["reason"] == "no_capture"
    assert cb.decide(_safe(playing=False))["reason"] == "not_playing"


def test_js_has_no_loopback_and_stops_on_drm():
    assert "encrypted" in cb.before_load_js() and "collegeboard_early" in cb.before_load_js()
    assert "getDisplayMedia" not in cb.CAPTURE_JS
    assert "DRM-protected" in cb.CAPTURE_JS or "copy-protected" in cb.CAPTURE_JS + cb.MSG["drm"]
    assert "credentials:'omit'" in cb.CAPTURE_JS.replace(" ", "") or "credentials:'omit'" in cb.CAPTURE_JS
    assert "redirect:'error'" in cb.CAPTURE_JS or "redirect: 'error'" in cb.CAPTURE_JS.replace(" ","")


def test_captions_transcript_source():
    t = cb.captions_transcript({"language": "en", "kind": "captions", "cues": [
        {"start": 0, "end": 2, "text": SYN}, {"start": 2, "end": 4, "text": "Two."}]},
        EXAMPLE, "T", 10)
    assert (t.source, t.method) in cb.ALLOWED and t.engine is None and t.segments


# ---- Bridge + server ----

class Fake:
    def __init__(self):
        self.posts, self.jobs, self.stops, self.recs = [], [], [], []
    def post(self, path, body):
        self.posts.append((path, body)); jid = "job1"; self.jobs.append(jid); return {"id": jid}
    def record(self, wid, action): self.recs.append((wid, action))
    def on_job(self, jid): self.jobs.append(jid)
    def on_stop(self, d): self.stops.append(d)


def test_bridge_only_exposes_collegeboard_methods():
    f = Fake()
    b = cb.Bridge(f.post, f.record, f.on_job, f.on_stop)
    names = sorted(n for n in dir(b) if not n.startswith("_"))
    assert names == ["collegeboard_advance", "collegeboard_audio", "collegeboard_decide",
                     "collegeboard_early", "collegeboard_pending", "collegeboard_set_queue"]
    assert b.collegeboard_early({"nonce": cb.EARLY_MARK, "eme_requested": False, "encrypted_seen": False}) is True
    assert b.collegeboard_early({"nonce": "nope"}) is False
    d = b.collegeboard_decide(_safe(tracks=[{"language": "en", "kind": "captions",
                                            "cues": [{"start": 0, "end": 1, "text": SYN}]}]))
    # decide pops track before return after posting — action captions
    assert d["action"] == "captions"
    assert f.posts[0][0] == "/api/collegeboard/captions"


def test_bridge_early_drm_wins_and_queue():
    f = Fake()
    b = cb.Bridge(f.post, f.record, f.on_job, f.on_stop)
    b.collegeboard_early({"nonce": cb.EARLY_MARK, "eme_requested": True, "encrypted_seen": False})
    b.collegeboard_early({"nonce": cb.EARLY_MARK, "eme_requested": False, "encrypted_seen": False})
    assert b.collegeboard_decide(_safe())["reason"] == "drm"
    q = b.collegeboard_set_queue([
        {"apd": "xgp6tmvhlm", "title": "A", "url": EXAMPLE, "course": "30", "unit": "2"},
        {"apd": "abcdefghij", "title": "B", "url": "https://apclassroom.collegeboard.org/30/home?apd=abcdefghij&unit=2"},
    ])
    assert q["total"] == 2
    p = b.collegeboard_pending()
    assert p["index"] == 1 and p["video"]["apd"] == "xgp6tmvhlm" and p["done"] is False
    assert b.collegeboard_advance()["video"]["apd"] == "abcdefghij"
    assert b.collegeboard_advance()["done"] is True


def _post(live, path, body):
    s, base, token = live if len(live) == 3 else (live[0], live[1] if False else None, live[-1])
    # test_ui_server / test_ramsey style: (srv, ...) or a fixture
    raise NotImplementedError


def test_server_collegeboard_captions_and_need_signin(tmp_path, monkeypatch):
    srv = server.serve(0, core.History(tmp_path))
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    tok = {server.TOKEN_HEADER: server.TOKEN, "Content-Type": "application/json"}

    def post(path, body):
        req = urllib.request.Request(base + path, json.dumps(body).encode(), tok)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    # no apd -> need_signin, no job
    code, body = post("/api/collegeboard", {"url": "https://apclassroom.collegeboard.org/30/home?unit=2"})
    assert code == 200 and body.get("need_signin") is True

    # bad host
    code, body = post("/api/collegeboard", {"url": "https://evil.example/30/home?apd=xgp6tmvhlm"})
    assert code == 400

    # instant path with mocked opener
    class Resp(io.BytesIO):
        def __init__(self):
            super().__init__((FIX / "wistia_embed_captions.json").read_bytes())
            self.url = "https://fast.wistia.com/embed/medias/xgp6tmvhlm.json"
        def __enter__(self): return self
        def __exit__(self, *a): pass
    monkeypatch.setattr(cb, "fetch_embed_json", lambda apd, opener=None: _embed())
    code, body = post("/api/collegeboard", {"url": EXAMPLE})
    assert code == 200 and "id" in body
    # wait briefly for job
    import time
    job = None
    for _ in range(40):
        req = urllib.request.Request(base + "/api/job/" + body["id"], headers={server.TOKEN_HEADER: server.TOKEN})
        job = json.loads(urllib.request.urlopen(req).read())
        if job["state"] != "running":
            break
        time.sleep(0.05)
    assert job["state"] == "done", job
    t = server.HIST.get(job["result"])
    assert t.source == "collegeboard" and t.method == "captions" and t.segments

    # captions endpoint
    code, body = post("/api/collegeboard/captions", {"track": {"language": "en", "kind": "captions",
                    "cues": [{"start": 0, "end": 1, "text": SYN}]}, "url": EXAMPLE, "title": "T"})
    assert code == 200 and "id" in body

    # audio refused without a capture decision
    code, body = post("/api/collegeboard/audio", {"window": "w1", "data": base64.b64encode(b"syn").decode(),
                                                 "url": EXAMPLE, "title": "T"})
    assert code == 403
    server.record_collegeboard_decision("w1", "capture")
    # valid base64 is accepted (job may then fail on transcribe; we only care the request is allowed)
    code, body = post("/api/collegeboard/audio", {"window": "w1", "data": base64.b64encode(b"syn").decode(),
                                                 "url": EXAMPLE, "title": "T"})
    assert code == 200
    # one-shot
    code, body = post("/api/collegeboard/audio", {"window": "w1", "data": base64.b64encode(b"syn").decode(),
                                                 "url": EXAMPLE, "title": "T"})
    assert code == 403
    srv.shutdown()


def test_api_view_collegeboard():
    d = core.api_view({"source": "collegeboard", "method": "captions", "created": 1, "engine": None})
    assert d["source_kind"] == "collegeboard" and d["method_kind"] == "captions"
