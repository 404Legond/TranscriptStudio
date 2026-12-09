import json, os, pytest, urllib.request
from pathlib import Path
from transcriber import core, server

def test_youtube_id():
    for u in ["https://www.youtube.com/watch?v=jNQXAC9IVRw","youtu.be/jNQXAC9IVRw","https://m.youtube.com/watch?v=jNQXAC9IVRw&t=3",
              "https://www.youtube.com/shorts/jNQXAC9IVRw","jNQXAC9IVRw"]:
        assert core.youtube_id(u) == "jNQXAC9IVRw"
    assert core.youtube_id("https://evil.com/watch?v=jNQXAC9IVRw") is None
    assert core.youtube_id("hello") is None

def test_ramsey_url():
    assert core.is_ramsey_url("https://www.ramseysolutions.com/x")
    assert not core.is_ramsey_url("https://ramseysolutions.com.evil.io/x")

def _t():
    return core.Transcript("abcdef012345","youtube","u","My: Title?","captions","en",1.0,
        [core.Segment(0,2,"Hello there."),core.Segment(65,67,"Café ünïcode.")])

@pytest.mark.parametrize("fmt", ["txt","markdown","pdf","docx"])
def test_exports(tmp_path, fmt):
    p = core.export(_t(), fmt, tmp_path)
    assert p.exists() and p.stat().st_size > 0 and ":" not in p.name and "?" not in p.name
    if fmt in ("txt","markdown"):
        s = p.read_text(encoding="utf-8"); assert "[1:05] Café ünïcode." in s

def test_history_roundtrip_and_id_guard(tmp_path):
    h = core.History(tmp_path); h.save(_t())
    assert h.list()[0]["words"] == 4 and h.get("abcdef012345").segments[1].text == "Café ünïcode."
    with pytest.raises(KeyError): h.get("../../etc")
    h.delete("abcdef012345"); assert h.list() == []

def test_ramsey_js_has_no_loopback_and_stops_on_drm():
    from transcriber import ramsey
    assert "encrypted" in ramsey.before_load_js() and "DRM-protected" in ramsey.CAPTURE_JS + ramsey.MSG["drm"]
    assert "getDisplayMedia" not in ramsey.CAPTURE_JS

@pytest.mark.skipif(not os.environ.get("NET_TESTS"), reason="network")
def test_real_youtube_captions():
    t = core.youtube_transcript("https://www.youtube.com/watch?v=jNQXAC9IVRw")
    assert t.method in ("captions", "auto_captions") and any("elephants" in s.text for s in t.segments)


def test_clean_caption_and_noise():
    assert core.clean_caption("<c>Hello</c> &amp;\nworld") == "Hello & world"
    assert core.clean_caption("[Music]") == "" and core.clean_caption("(applause)") == ""


def test_dedupe_rolling_drops_repeated_prefix_only():
    S = core.Segment
    out = core.dedupe_rolling([S(0,1,"so today"), S(1,2,"so today we talk"), S(2,3,"we talk"), S(3,4,"we talk")])
    assert [s.text for s in out] == ["so today", "we talk"] and out[-1].end == 4


def test_parse_json3():
    d = {"events": [{"tStartMs": 1500, "dDurationMs": 2000, "segs": [{"utf8": "Hi "}, {"utf8": "there"}]},
                    {"tStartMs": 4000, "aAppend": 1}, {"tStartMs": 5000, "segs": [{"utf8": "\n"}]}]}
    s = core.parse_json3(d)
    assert len(s) == 1 and s[0].text == "Hi there" and s[0].start == 1.5 and s[0].end == 3.5


@pytest.mark.parametrize("msg,want", [
    ("ERROR: [youtube] x: Private video. Sign in if you've been granted access", "private"),
    ("ERROR: Join this channel to get access to members-only content", "members"),
    ("ERROR: Sign in to confirm your age. This video may be inappropriate for some users.", "age-restricted"),
    ("ERROR: Video unavailable", "isn't available"),
])
def test_friendly_errors(msg, want):
    assert want in core.friendly_youtube_error(Exception(msg))
    assert core.friendly_youtube_error(Exception("HTTP 500")) is None


def test_blocked_video_stops_without_audio_fallback(monkeypatch):
    def boom(url): raise core.YouTubeUnavailable("This video is private, so there's no transcript to get.")
    monkeypatch.setattr(core, "youtube_info", boom)
    called = []
    monkeypatch.setattr(core, "youtube_audio", lambda *a, **k: called.append(1))
    with pytest.raises(core.YouTubeUnavailable, match="private"):
        core.youtube_transcript("https://youtu.be/jNQXAC9IVRw")
    assert not called


def test_ytdlp_fallback_used_and_source_recorded(monkeypatch):
    monkeypatch.setattr(core, "youtube_info", lambda u: {"title": "T"})
    monkeypatch.setattr(core, "youtube_captions", lambda v: None)
    monkeypatch.setattr(core, "ytdlp_captions", lambda i: ([core.Segment(0, 1, "hi")], "captions (auto-generated)|en"))
    t = core.youtube_transcript("jNQXAC9IVRw")
    assert t.source == "youtube" and t.method == "auto_captions" and t.language == "en" and t.title == "T"


@pytest.mark.parametrize("caps,want", [((["h"], "captions|en"), "captions"),
                                       ((["a"], "captions (auto-generated)|en"), "auto_captions"), (None, "whisper")])
def test_each_path_sets_one_spec_source(monkeypatch, caps, want):
    monkeypatch.setattr(core, "youtube_info", lambda u: {"title": "T"})
    c = None if caps is None else ([core.Segment(0, 1, caps[0][0])], caps[1])
    monkeypatch.setattr(core, "youtube_captions", lambda v: c)
    monkeypatch.setattr(core, "ytdlp_captions", lambda i: None)
    monkeypatch.setattr(core, "youtube_audio", lambda *a, **k: "x")
    monkeypatch.setattr(core, "transcribe_file", lambda *a, **k: ([core.Segment(0, 1, "w")], "en", "small"))
    t = core.youtube_transcript("jNQXAC9IVRw")
    assert (t.source, t.method) == ("youtube", want)
    assert t.engine == ("small" if want == "whisper" else None)


def test_every_youtubedl_call_gets_base_opts():
    import inspect, re as _re
    src = inspect.getsource(core)
    calls = _re.findall(r"YoutubeDL\((.{0,40})", src)
    assert calls and all("ytdlp_base_opts" in c or c.startswith("opts") for c in calls)
    assert "**ytdlp_base_opts()" in inspect.getsource(core.youtube_audio)
