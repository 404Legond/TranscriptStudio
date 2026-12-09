"""Local API hardening: token, Host/Origin allowlist, JSON-only, size caps, export folder allowlist."""
import json, time, http.client
import pytest
from transcriber import server, core


@pytest.fixture()
def srv(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "data_dir", lambda: tmp_path)
    h = core.History(tmp_path)
    s = server.serve(history=h)
    t = core.Transcript("a" * 12, "youtube", "https://www.youtube.com/watch?v=x", "Fixture (test only)",
                        "captions", "en", time.time(), [core.Segment(0.0, 1.0, "hello")])
    h.save(t)
    yield s, t, tmp_path
    s.shutdown()


def req(s, method, path, body=None, headers=None, raw=None):
    port = s.server_address[1]
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    hd = {"Host": f"127.0.0.1:{port}"}
    hd.update(headers or {})
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    c.request(method, path, body=data, headers=hd)
    r = c.getresponse()
    return r.status, r.read()


def ok_headers(extra=None):
    h = {server.TOKEN_HEADER: server.TOKEN, "Content-Type": "application/json"}
    h.update(extra or {})
    return h


def test_api_requires_token(srv):
    s, *_ = srv
    assert req(s, "GET", "/api/history")[0] == 401
    assert req(s, "GET", "/api/history", headers={server.TOKEN_HEADER: "wrong"})[0] == 401
    assert req(s, "GET", "/api/history", headers={server.TOKEN_HEADER: server.TOKEN})[0] == 200


def test_post_without_token_cannot_write(srv):
    s, t, _ = srv
    code, _ = req(s, "POST", "/api/delete", {"id": t.id}, {"Content-Type": "application/json"})
    assert code == 401
    assert req(s, "GET", f"/api/transcript/{t.id}", headers={server.TOKEN_HEADER: server.TOKEN})[0] == 200


def test_text_plain_simple_request_refused(srv):
    s, t, _ = srv
    code, _ = req(s, "POST", "/api/delete", raw=json.dumps({"id": t.id}).encode(),
                  headers={server.TOKEN_HEADER: server.TOKEN, "Content-Type": "text/plain"})
    assert code == 415


def test_bad_host_and_origin_refused(srv):
    s, *_ = srv
    assert req(s, "GET", "/", headers={"Host": "evil.example:80"})[0] == 403
    assert req(s, "GET", "/api/history", headers=ok_headers({"Origin": "https://evil.example"}))[0] == 403
    port = s.server_address[1]
    assert req(s, "GET", "/api/history", headers=ok_headers({"Origin": f"http://127.0.0.1:{port}"}))[0] == 200


def test_ui_page_gets_token_injected(srv):
    s, *_ = srv
    code, body = req(s, "GET", "/")
    assert code == 200 and b'<meta name="ts-token" content="' + server.TOKEN.encode() in body and b"__TS_TOKEN__" not in body


def test_body_size_capped(srv, monkeypatch):
    s, *_ = srv
    monkeypatch.setattr(server, "MAX_BODY", 100)
    code, _ = req(s, "POST", "/api/delete", {"id": "x" * 500}, ok_headers())
    assert code == 413


def test_export_only_to_default_or_picked_folder(srv, tmp_path_factory):
    s, t, root = srv
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    code, _ = req(s, "POST", "/api/export", {"id": t.id, "fmt": "txt", "dir": str(elsewhere)}, ok_headers())
    assert code == 403 and not any(elsewhere.iterdir())
    code, body = req(s, "POST", "/api/export", {"id": t.id, "fmt": "txt"}, ok_headers())
    assert code == 200 and json.loads(body)["path"].startswith(str(root))
    server.allow_export_dir(elsewhere)
    try:
        code, _ = req(s, "POST", "/api/export", {"id": t.id, "fmt": "txt", "dir": str(elsewhere)}, ok_headers())
        assert code == 200 and any(elsewhere.iterdir())
    finally:
        server.EXPORT_DIRS.clear()



# ---- follow-up (fix/server-hardening-fu). Transcript text below is synthetic. ----
import base64, os, tempfile
from pathlib import Path


def test_null_origin_refused(srv):
    s, *_ = srv
    assert req(s, "GET", "/api/history", headers=ok_headers({"Origin": "null"}))[0] == 403


def test_missing_content_length_411(srv):
    s, *_ = srv
    port = s.server_address[1]
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.putrequest("POST", "/api/delete", skip_host=True)
    for k, v in {"Host": f"127.0.0.1:{port}", **ok_headers()}.items(): c.putheader(k, v)
    c.endheaders()
    assert c.getresponse().status == 411


def test_cap_values():
    assert server.MAX_BODY == 2 << 20 and server.MAX_AUDIO_BODY == 200 << 20
    assert server.MAX_CUES == 20000 and server.MAX_TEXT_CHARS == 2000


def test_audio_body_cap(srv, monkeypatch):
    s, *_ = srv
    monkeypatch.setattr(server, "MAX_AUDIO_BODY", 100)
    assert (server.record_ramsey_decision("w", "capture"), req(s, "POST", "/api/ramsey/audio", {"window": "w", "data": "A" * 500}, ok_headers()))[1][0] == 413


def test_check_cues_limits():
    server.check_cues([{"start": 0, "end": 1, "text": "x" * server.MAX_TEXT_CHARS}])
    for bad in ([{"text": "x"}] * (server.MAX_CUES + 1), [{"text": "x" * (server.MAX_TEXT_CHARS + 1)}], "nope"):
        with pytest.raises(server.HTTPError) as e:
            server.check_cues(bad)
        assert e.value.code == 413


def _wait(s, jid):
    for _ in range(250):
        code, body = req(s, "GET", f"/api/job/{jid}", headers={server.TOKEN_HEADER: server.TOKEN})
        j = json.loads(body)
        if j["state"] != "running": return j
        time.sleep(0.02)
    raise AssertionError("job hung")


@pytest.mark.parametrize("fail", [False, True])
def test_temp_audio_removed_after_job(srv, monkeypatch, fail):
    s, *_ = srv
    seen = {}
    def fake(p, e, pr):
        seen["dir"] = p.parent; assert p.exists()
        if fail: raise RuntimeError("synthetic failure")
        return [core.Segment(0, 1, "synthetic")], "en", "synthetic"
    monkeypatch.setattr(core, "transcribe_file", fake)
    code, body = (server.record_ramsey_decision("w", "capture"), req(s, "POST", "/api/ramsey/audio", {"window": "w", "data": base64.b64encode(b"syn").decode()}, ok_headers()))[1]
    assert code == 200
    j = _wait(s, json.loads(body)["id"])
    assert j["state"] == ("error" if fail else "done")
    for _ in range(100):   # cleanup runs in the job's finally, just after the state flips
        if not seen["dir"].exists(): break
        time.sleep(0.02)
    assert not seen["dir"].exists()


def test_bad_base64_makes_no_temp_dir(srv):
    s, *_ = srv
    before = set(Path(tempfile.gettempdir()).glob("ts-audio-*"))
    assert (server.record_ramsey_decision("w", "capture"), req(s, "POST", "/api/ramsey/audio", {"window": "w", "data": "!!not base64!!"}, ok_headers()))[1][0] == 400
    assert set(Path(tempfile.gettempdir()).glob("ts-audio-*")) == before


def test_history_save_atomic_and_url_cleaned(tmp_path, monkeypatch):
    h = core.History(tmp_path)
    t = core.Transcript("b" * 12, "ramsey", "https://www.ramseysolutions.com/l?session=s#t=5", "T", "captions", "en", 1.0,
                        [core.Segment(0, 1, "synthetic")])
    h.save(t)
    assert sorted(p.name for p in h.root.iterdir()) == ["b" * 12 + ".json"]
    assert h.get("b" * 12).url == "https://www.ramseysolutions.com/l"
    monkeypatch.setattr(core.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("synthetic")))
    t.url = "https://www.ramseysolutions.com/new"
    with pytest.raises(OSError):
        h.save(t)
    assert h.get("b" * 12).url == "https://www.ramseysolutions.com/l"
    assert sorted(p.name for p in h.root.iterdir()) == ["b" * 12 + ".json"]


def test_clean_url_youtube():
    assert core.clean_url("https://youtu.be/jNQXAC9IVRw?t=3#x") == "https://www.youtube.com/watch?v=jNQXAC9IVRw"
    assert core.clean_url("https://www.youtube.com/watch?v=jNQXAC9IVRw&list=L") == "https://www.youtube.com/watch?v=jNQXAC9IVRw"


def test_engine_field_backward_compatible():
    d = {"id": "c" * 12, "source": "youtube", "url": "u", "title": "t", "method": "captions", "language": "en",
         "created": 1.0, "segments": [], "note": ""}
    assert core.Transcript.from_dict(d).engine is None


# ---- moved from test_core.py ----
import urllib.request


def _t():
    return core.Transcript("abcdef012345","youtube","u","My: Title?","captions","en",1.0,
        [core.Segment(0,2,"Hello there."),core.Segment(65,67,"Café ünïcode.")])


def test_server_api(tmp_path):
    srv = server.serve(0, core.History(tmp_path)); base = f"http://127.0.0.1:{srv.server_address[1]}"
    server.HIST.save(_t())
    r = urllib.request.Request(base+"/api/history", headers={server.TOKEN_HEADER: server.TOKEN})
    assert json.loads(urllib.request.urlopen(r).read())[0]["id"] == "abcdef012345"
    assert b"Transcript Studio" in urllib.request.urlopen(base+"/").read()
    srv.shutdown()


def test_token_generated_per_serve(tmp_path):
    s1 = server.serve(history=core.History(tmp_path)); t1 = server.TOKEN; s1.shutdown()
    s2 = server.serve(history=core.History(tmp_path)); t2 = server.TOKEN; s2.shutdown()
    assert t1 and t2 and t1 != t2


def test_ui_reads_token_from_meta(srv):
    s, *_ = srv
    code, body = req(s, "GET", "/")
    assert f'<meta name="ts-token" content="{server.TOKEN}">'.encode() in body
    code, js = req(s, "GET", "/ui/app.js")   # UI script moved out of index.html (strict CSP)
    assert code == 200 and b"meta[name=\"ts-token\"]" in js


def test_400_does_not_echo_exception(srv, monkeypatch):
    s, *_ = srv
    def boom(*a, **k): raise ValueError("SECRET-DETAIL")
    monkeypatch.setattr(server, "_job", boom)
    code, body = req(s, "POST", "/api/youtube", {"url": "u"}, ok_headers())
    assert code == 400 and json.loads(body) == {"error": "bad request"} and b"SECRET" not in body


def test_export_refuses_existing_symlink(srv, tmp_path_factory):
    s, t, root = srv
    d = tmp_path_factory.mktemp("picked"); target = tmp_path_factory.mktemp("outside") / "victim.txt"
    target.write_text("keep")
    (d / "Fixture (test only).txt").symlink_to(target)
    server.allow_export_dir(d)
    try:
        code, _ = req(s, "POST", "/api/export", {"id": t.id, "fmt": "txt", "dir": str(d)}, ok_headers())
        assert code == 403 and target.read_text() == "keep"
    finally:
        server.EXPORT_DIRS.clear()


def test_export_post_write_parent_check(srv, monkeypatch, tmp_path_factory):
    s, t, root = srv
    elsewhere = tmp_path_factory.mktemp("escape")
    def evil(t, fmt, dest, stamps=True):
        p = elsewhere / "x.txt"; p.write_text("synthetic"); return p
    monkeypatch.setattr(core, "export", evil)
    code, _ = req(s, "POST", "/api/export", {"id": t.id, "fmt": "txt"}, ok_headers())
    assert code == 403


def test_non_object_json_rejected(srv):
    s, *_ = srv
    code, body = req(s, "POST", "/api/delete", raw=b"[1,2]", headers=ok_headers())
    assert code == 400 and json.loads(body) == {"error": "bad request"}



@pytest.mark.parametrize("hdr", [None, ""])
def test_empty_server_token_never_matches(srv, monkeypatch, hdr):
    s, *_ = srv
    monkeypatch.setattr(server, "TOKEN", "")
    headers = {} if hdr is None else {server.TOKEN_HEADER: hdr}
    assert req(s, "GET", "/api/history", headers=headers)[0] == 401
    assert req(s, "POST", "/api/delete", {"id": "x"}, {**headers, "Content-Type": "application/json"})[0] == 401
