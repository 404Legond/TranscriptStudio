"""Server routes added on feat/ui-reader. Uses tests/fixtures (FIXTURE data, not product data)."""
import json, urllib.request, urllib.error
from pathlib import Path
import pytest
from transcriber import core, server

FIX = Path(__file__).parent / "fixtures"


def get(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers={server.TOKEN_HEADER: server.TOKEN}))


@pytest.fixture
def base(tmp_path):
    srv = server.serve(0, core.History(tmp_path))
    server.HIST.save(core.Transcript.from_dict(json.loads((FIX / "transcript_fixture.json").read_text("utf-8"))))
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_static_assets_and_csp(base):
    r = urllib.request.urlopen(base + "/")
    assert "script-src 'self'" in r.headers["Content-Security-Policy"]
    html = r.read().decode()
    assert "<script src=\"/ui/app.js\">" in html and " on" + "click=" not in html and "onkeydown" not in html
    js = urllib.request.urlopen(base + "/ui/app.js")
    assert js.headers["Content-Type"].startswith("text/javascript") and b"addEventListener" in js.read()
    assert urllib.request.urlopen(base + "/ui/app.css").headers["Content-Type"].startswith("text/css")


@pytest.mark.parametrize("p", ["/ui/../server.py", "/ui/index.html.bak", "/ui/%2e%2e/core.py", "/ui/"])
def test_static_whitelist(base, p):
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(base + p)
    assert e.value.code == 404


def test_js_never_uses_innerhtml():
    js = (Path(core.__file__).parent / "ui" / "app.js").read_text()
    assert "innerHTML" not in js and "eval(" not in js


def test_transcript_derived_fields(base):
    d = json.loads(get(base + "/api/transcript/f1e7a0e00001").read())
    assert d["source_kind"] == "youtube" and d["method_kind"] == "auto_captions"
    assert d["created_at"].endswith("Z") and d["segments"][0]["start"] == 0
    h = json.loads(get(base + "/api/history").read())[0]
    assert h["method_kind"] == "auto_captions" and h["source_kind"] == "youtube"


@pytest.mark.parametrize("m,k", [("captions", "captions"), ("auto_captions", "auto_captions"), ("whisper", "whisper"),
    ("captions (auto-generated)", "auto_captions"), ("local whisper (small)", "whisper"), ("<img>", "unknown"), ("", "unknown")])
def test_method_kind(m, k):
    assert core.method_kind(m) == k


def test_unknown_source():
    assert core.api_view({"source": "<x>", "method": "?", "created": 0})["source_kind"] == "unknown"


def test_export_from_fixture(base, tmp_path):
    server.allow_export_dir(str(tmp_path))
    req = urllib.request.Request(base + "/api/export", json.dumps({"id": "f1e7a0e00001", "fmt": "txt", "dir": str(tmp_path), "stamps": False}).encode(),
                                 {"Content-Type": "application/json", server.TOKEN_HEADER: server.TOKEN})
    p = Path(json.loads(urllib.request.urlopen(req).read())["path"])
    assert "Unicode check: café" in p.read_text("utf-8")


def test_engine_roundtrip_and_history(tmp_path):
    h = core.History(tmp_path)
    h.save(core.Transcript.from_dict(json.loads((FIX / "transcript_fixture_ramsey.json").read_text("utf-8"))))
    d = core.api_view(h.get("f1e7a0e00002").to_dict())
    assert d["engine"] == "small" and d["source_kind"] == "ramsey" and d["method_kind"] == "whisper"


STOP_REASONS = ["drm", "drm_unknown", "unknown_player", "no_capture", "no_media", "not_playing"]


def _stops():
    import re
    js = (Path(core.__file__).parent / "ui" / "stops.js").read_text("utf-8")
    m = re.search(r"/\*STOPS-BEGIN\*/(.*?)/\*STOPS-END\*/", js, re.S)
    generic = re.search(r'RAMSEY_STOP_GENERIC = "([^"]+)"', js).group(1)
    return json.loads(m.group(1)), generic


@pytest.mark.parametrize("reason", STOP_REASONS)
def test_ramsey_stop_reason_message(reason):
    stops, generic = _stops()
    msg = stops[reason]
    assert msg.endswith("Nothing was recorded.") and msg != generic
    assert "DRM-protected" not in msg and "<" not in msg


def test_ramsey_stop_set_and_generic():
    stops, generic = _stops()
    assert set(stops) == set(STOP_REASONS) and generic.endswith("Nothing was recorded.")
    js = (Path(core.__file__).parent / "ui" / "app.js").read_text("utf-8")
    assert "window.showRamseyStop" in js and "window.ramseyStopMessage(reason)" in js and "pick('ramsey')" in js


def test_page_token_injected(base):
    html = urllib.request.urlopen(base + "/").read().decode()
    assert server.TOKEN and f'<meta name="ts-token" content="{server.TOKEN}">' in html and "__TS_TOKEN__" not in html
    js = (Path(core.__file__).parent / "ui" / "app.js").read_text("utf-8")
    assert "meta[name=\\\"ts-token\\\"]" in js or 'meta[name="ts-token"]' in js
    assert js.count("fetch(") == 1 and "'X-TS-Token': TS_TOKEN" in js


def test_index_has_no_inline_script_or_handlers():
    import re
    html = (Path(core.__file__).parent / "ui" / "index.html").read_text("utf-8")
    for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html, re.S | re.I):
        assert "src=" in m.group(1) and m.group(2).strip() == "", m.group(0)[:80]
    assert not re.search(r"<[^>]*\son[a-z]+\s*=", html, re.I)
    assert "style=" not in html


@pytest.mark.parametrize("eng,want", [(None, None), ("", None), ("  ", None), ("local whisper (small)", "local whisper (small)")])
def test_engine_none_or_empty_is_absent(eng, want):
    t = core.Transcript("abcdefabcdef", "youtube", "u", "t", "whisper", "en", 0.0, [], engine=eng)
    assert core.api_view(t.to_dict())["engine"] == want
    assert core.Transcript("abcdefabcdef", "youtube", "u", "t", "captions", "en", 0.0).engine is None


BAD_UI_PATHS = ["/ui/../server.py", "/ui/%2e%2e/server.py", "/ui/..%5cserver.py", "/ui//etc/passwd",
                "/ui/C:%5cWindows", "/ui/notlisted.js", "/ui/APP.JS"]


@pytest.mark.parametrize("path", BAD_UI_PATHS)
def test_ui_path_traversal_404_and_reads_nothing(base, path, monkeypatch):
    import http.client
    reads = []
    real = Path.read_bytes
    def spy(self):
        reads.append(self); return real(self)
    monkeypatch.setattr(Path, "read_bytes", spy)
    host, port = base.split("//")[1].split(":")
    c = http.client.HTTPConnection(host, int(port)); c.request("GET", path)   # raw path, no client normalisation
    r = c.getresponse(); body = r.read(); c.close()
    assert r.status == 404 and b"import" not in body and b"root:" not in body
    assert reads == [], reads


@pytest.mark.parametrize("name,ctype", [("app.js", "text/javascript"), ("stops.js", "text/javascript"), ("app.css", "text/css")])
def test_ui_allowed_headers(base, name, ctype):
    r = urllib.request.urlopen(base + "/ui/" + name)
    assert r.headers["Content-Type"].startswith(ctype) and r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.read() == (Path(core.__file__).parent / "ui" / name).read_bytes()


def test_static_map_is_fixed_files_in_ui():
    ui = (Path(core.__file__).parent / "ui").resolve()
    for k, (f, _) in server.STATIC.items():
        assert k.startswith("/ui/") and f.resolve().parent == ui and f.name == k[4:]


def test_status_exposes_flag_not_key(base, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-FIXTURE-not-a-real-key")
    raw = get(base + "/api/status").read()
    assert json.loads(raw)["openai"] is True and b"sk-FIXTURE" not in raw
    monkeypatch.delenv("OPENAI_API_KEY")
    assert json.loads(get(base + "/api/status").read())["openai"] is False


def test_deps_cancel_route_and_state(base, monkeypatch):
    from transcriber import deps
    monkeypatch.setitem(deps.STATE, "state", "running"); deps.CANCEL.clear()
    req = urllib.request.Request(base + "/api/deps/cancel", b"{}", {"Content-Type": "application/json", server.TOKEN_HEADER: server.TOKEN})
    urllib.request.urlopen(req).read()
    assert deps.CANCEL.is_set()
    deps.CANCEL.clear()
    bad = urllib.request.Request(base + "/api/deps/cancel", b"{}", {"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(bad)
    assert e.value.code == 401


def test_deps_cancel_stops_install(tmp_path, monkeypatch):
    import time
    from transcriber import deps
    class D:  # FIXTURE dep
        name = "model"; label = "FIXTURE model"; files = []
    def fake_install(dep, root, prog, **kw):
        for i in range(200):
            prog(dep.name, i / 2, "FIXTURE"); time.sleep(0.01)
    monkeypatch.setattr(deps, "installed", lambda d, r=None: False)
    monkeypatch.setattr(deps, "install", fake_install)
    monkeypatch.setitem(deps.STATE, "state", "idle")
    deps.start_install(tmp_path, manifest=[D()]); time.sleep(0.05); deps.cancel_install()
    for _ in range(100):
        if deps.STATE["state"] != "running": break
        time.sleep(0.02)
    assert deps.STATE["state"] == "cancelled"


def test_ui_polish_strings():
    ui = Path(core.__file__).parent / "ui"
    js, html = (ui / "app.js").read_text("utf-8"), (ui / "index.html").read_text("utf-8")
    assert "Sign in to your Ramsey account in the window that opens" in js
    assert "Preparing speech model, one-time" in js and "/api/deps/cancel" in js
    assert "sends audio to OpenAI, off-device" in html and 'id="setupCancel"' in html and 'id="setupRetry"' in html
    assert "srcLabel(x) + ' · ' + methLabel(x)" in js and "status.openai !== true" in js
