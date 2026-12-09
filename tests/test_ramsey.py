"""Ramsey lane unit tests. All fixtures here are SYNTHETIC (made-up cue text and player states);
they are not Ramsey content and make no claim about how Ramsey's real player behaves."""
from transcriber import ramsey as r

SYN = "[synthetic fixture]"


def cue(s, e, t): return {"start": s, "end": e, "text": t}


def test_clean_text_strips_vtt_tags_and_entities():
    assert r.clean_text("<v Speaker>Hello&amp; <b>world</b></v>\n ") == "Hello& world"


def test_parse_cues_sorts_drops_invalid_and_dedupes():
    out = r.parse_cues([cue(2, 3, "b"), cue(0, 1, "a"), cue(0.5, 1.2, "a"), cue(5, 4, "bad"),
                        {"start": "x", "end": 1, "text": "z"}, cue(6, 7, "   ")])
    assert out == [cue(0, 1.2, "a"), cue(2, 3, "b")]


def test_parse_cues_collapses_rollup_captions():
    out = r.parse_cues([cue(0, 2, "save"), cue(2, 4, "save money"), cue(4, 6, "save money every month")])
    assert out == [cue(0, 6, "save money every month")]


def test_merge_cues_joins_close_cues_and_respects_limits():
    segs = r.merge_cues([cue(0, 2, "one"), cue(2.5, 4, "two"), cue(10, 11, "three")])
    assert [s["text"] for s in segs] == ["one two", "three"]
    long = r.merge_cues([cue(i, i + 1, f"w{i}") for i in range(0, 30)], max_len=10)
    assert all(s["end"] - s["start"] <= 10 for s in long)


def test_pick_track_prefers_english_captions():
    tracks = [{"language": "es", "kind": "captions", "cues": [cue(0, 1, "hola")]},
              {"language": "en", "kind": "subtitles", "cues": [cue(0, 1, "hi")]},
              {"language": "en-US", "kind": "captions", "cues": [cue(0, 1, "hi")]},
              {"language": "en", "kind": "captions", "cues": []},
              {"language": "en", "kind": "chapters", "cues": [cue(0, 1, "ch")]}]
    assert r.pick_track(tracks)["language"] == "en-US"
    assert r.pick_track([tracks[0]])["language"] == "es"
    assert r.pick_track([]) is None


BASE = dict(has_media=True, playing=True, same_origin_media=True, media_kind="url", early_hook=True, cross_origin_players=0,
            drm=False, capture_stream=True, tracks=[])


def st(**k): return {**BASE, **k}


def test_decide_captions_win_even_if_drm():
    d = r.decide(st(drm=True, tracks=[{"language": "en", "kind": "captions", "cues": [cue(0, 1, SYN)]}]))
    assert d["action"] == "captions"


def test_decide_stops_cases():
    assert r.decide(st(drm=True))["reason"] == "drm"
    assert r.decide(st(cross_origin_players=1))["reason"] == "unknown_player"
    assert r.decide(st(same_origin_media=False))["reason"] == "unknown_player"
    assert r.decide(st(has_media=False))["reason"] == "no_media"
    assert r.decide(st(capture_stream=False))["reason"] == "no_capture"
    assert r.decide(st(playing=False))["reason"] == "not_playing"
    assert r.decide({})["reason"] == "drm_unknown"
    for d in (r.decide(st(drm=True)), r.decide(st(cross_origin_players=2)), r.decide(st(capture_stream=False))):
        assert d["action"] == "stop" and "Nothing was recorded" in d["message"]


def test_decide_capture_only_when_all_clear():
    assert r.decide(st())["action"] == "capture"
    assert r.decide(st(tracks=[{"language": "en", "kind": "captions", "cues": [cue(0, 1, "  ")]}]))["action"] == "capture"


def test_captions_transcript_fits_core_model():
    from transcriber import core
    t = r.captions_transcript({"language": "en", "kind": "captions",
                               "cues": [cue(0, 2, SYN + " one"), cue(2, 4, "two")]}, "https://www.ramseysolutions.com/x", "T", 100)
    assert isinstance(t, core.Transcript) and (t.source, t.method) in r.ALLOWED and t.method == "captions" and t.engine is None
    assert t.segments[0].text == SYN + " one two" and "4%" in t.note
    assert core.Transcript.from_dict(t.to_dict()) == t


def test_scripts_never_use_system_audio():
    js = r.CAPTURE_JS + r.before_load_js()
    for bad in ("getDisplayMedia", "getUserMedia", "loopback", "desktopCapturer"):
        assert bad not in js
    assert "mode='hidden'" in js and "mediaKeys" in js and "requestMediaKeySystemAccess" in js


def test_old_labels_retired():
    src = open(r.__file__).read()
    assert "ramsey_captions" not in src and "ramsey_whisper" not in src
    assert r.ALLOWED == {("ramsey", "captions"), ("ramsey", "whisper")}


import pytest

SAFETY = ("drm", "cross_origin_players", "same_origin_media", "media_kind", "capture_stream", "has_media", "playing")


@pytest.mark.parametrize("key", SAFETY)
def test_decide_fails_closed_when_safety_key_missing(key):
    s = st(); del s[key]
    d = r.decide(s)
    assert d["action"] == "stop" and "Nothing was recorded" in d["message"] or d["reason"] in ("no_media", "not_playing")
    assert d["action"] == "stop"


@pytest.mark.parametrize("key", SAFETY)
def test_decide_fails_closed_when_safety_key_none(key):
    assert r.decide(st(**{key: None}))["action"] == "stop"


def test_missing_drm_is_drm_unknown():
    s = st(); del s["drm"]
    d = r.decide(s)
    assert d["reason"] == "drm_unknown" and d["message"].endswith("Nothing was recorded.")


def test_captions_win_even_with_missing_safety_keys():
    d = r.decide({"tracks": [{"language": "en", "kind": "captions", "cues": [cue(0, 1, SYN)]}]})
    assert d["action"] == "captions"


def test_all_present_and_safe_captures():
    assert r.decide(st())["action"] == "capture"



# ---- labels, same-origin, bridge, one-shot audio gate (synthetic) ----
import base64, json, urllib.request, urllib.error
from transcriber import core, server


def test_whisper_path_label_and_engine(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "transcribe_file", lambda p, e, pr: ([core.Segment(0, 1, SYN)], "en", "local whisper (synthetic)"))
    t = server.ramsey_from_audio(tmp_path / "x.webm", "u", "T", "local")
    assert (t.source, t.method) == ("ramsey", "whisper") and t.engine == "local whisper (synthetic)"


def test_transcript_engine_backward_compatible():
    old = {"id": "abcdef012345", "source": "youtube", "url": "u", "title": "t", "method": "captions",
           "language": "en", "created": 1.0, "segments": [], "note": ""}
    assert core.Transcript.from_dict(old).engine is None


def test_same_origin_not_hardcoded():
    js = r.CAPTURE_JS
    assert "same_origin_media:true" not in js.replace(" ", "")
    assert "same_origin_media:sameOrigin(m)" in js
    for needle in ("currentSrc", "blob:", "mediasource:", "location.origin"):
        assert needle in js


class FakeServer:
    def __init__(self): self.posts, self.decisions, self.stops, self.jobs = [], {}, [], []
    def post(self, path, body): self.posts.append((path, body)); return {"id": "job1"}
    def record(self, wid, a): self.decisions[wid] = a


def _bridge():
    f = FakeServer()
    b = r.Bridge(f.post, f.record, on_job=f.jobs.append, on_stop=f.stops.append, window_id="w1")
    b.ramsey_early({"nonce": r.EARLY_MARK, "eme_requested": False, "encrypted_seen": False})   # verified before_load report
    return f, b


def test_bridge_exposes_only_decide_and_audio():
    _, b = _bridge()
    assert sorted(n for n in dir(b) if not n.startswith("_")) == ["ramsey_audio", "ramsey_decide", "ramsey_early"]


@pytest.mark.parametrize("reason,state", [("drm", st(drm=True)), ("drm_unknown", {}),
                                          ("unknown_player", st(cross_origin_players=1)), ("no_capture", st(capture_stream=False))])
def test_bridge_stop_notifies_and_posts_nothing(reason, state):
    f, b = _bridge()
    d = b.ramsey_decide(state)
    assert d["reason"] == reason and f.stops and not f.posts and f.decisions["w1"] == "stop"


def test_bridge_captions_posts_captions_only():
    f, b = _bridge()
    b.ramsey_decide(st(tracks=[{"language": "en", "kind": "captions", "cues": [cue(0, 1, SYN)]}]))
    assert [p for p, _ in f.posts] == ["/api/ramsey/captions"] and f.jobs == ["job1"]


def _post(base, path, body):
    req = urllib.request.Request(base + path, json.dumps(body).encode(), {"Content-Type": "application/json", server.TOKEN_HEADER: server.TOKEN})
    try:
        return 200, json.loads(urllib.request.urlopen(req).read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "transcribe_file", lambda p, e, pr: ([core.Segment(0, 1, SYN)], "en", "synthetic"))
    srv = server.serve(0, core.History(tmp_path))
    server.RAMSEY_DECISIONS.clear()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


AUDIO = {"data": base64.b64encode(b"synthetic-not-audio").decode(), "url": "u", "title": "T"}


def test_audio_refused_without_capture_decision(live):
    assert _post(live, "/api/ramsey/audio", {**AUDIO, "window": "w1"})[0] == 403
    server.record_ramsey_decision("w1", "stop")
    assert _post(live, "/api/ramsey/audio", {**AUDIO, "window": "w1"})[0] == 403


def test_audio_capture_decision_is_one_shot(live):
    server.record_ramsey_decision("w1", "capture")
    assert _post(live, "/api/ramsey/audio", {**AUDIO, "window": "w1"})[0] == 200
    assert _post(live, "/api/ramsey/audio", {**AUDIO, "window": "w1"})[0] == 403
    server.record_ramsey_decision("w2", "capture")
    assert _post(live, "/api/ramsey/audio", {**AUDIO, "window": "w1"})[0] == 403


def test_captions_endpoint_rejects_non_caption_tracks(live):
    for tr in ({"language": "en", "kind": "chapters", "cues": [cue(0, 1, SYN)]},
               {"language": "en", "kind": "captions", "cues": []}, "nope"):
        assert _post(live, "/api/ramsey/captions", {"track": tr})[0] == 400
    assert _post(live, "/api/ramsey/captions", {"track": {"language": "en", "kind": "captions", "cues": [cue(0, 1, SYN)]}})[0] == 200


def test_stop_leaves_no_history(live):
    f, b = _bridge()
    b.ramsey_decide(st(drm=True))
    assert server.HIST.list() == []
