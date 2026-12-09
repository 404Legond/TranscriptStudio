"""deps.py tests. TEST-ONLY: every URL points at a throwaway local HTTP server with fake payloads;
the fake hashes are computed from those payloads, never used for the real MANIFEST."""
import hashlib, io, json, threading, urllib.request, zipfile
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import pytest
from transcriber import deps, server, core

PAYLOAD = bytes(range(256)) * 1024          # 256 KiB fake "binary"
ZBUF = io.BytesIO()
with zipfile.ZipFile(ZBUF, "w") as z:
    z.writestr("pkg/bin/tool.exe", b"FAKE-EXE")
ZIP = ZBUF.getvalue()
H = lambda b: hashlib.sha256(b).hexdigest()


class FakeServer:
    """Serves /bin and /zip; supports Range; can cut a response short once (flaky=True)."""
    def __init__(self):
        self.flaky = 0; self.ranges = []; self.hits = 0; outer = self

        class Hd(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                outer.hits += 1
                body = {"/bin": PAYLOAD, "/zip": ZIP}.get(self.path)
                if body is None:
                    self.send_response(404); self.end_headers(); return
                start = 0; rng = self.headers.get("Range")
                outer.ranges.append(rng)
                if rng:
                    start = int(rng.split("=")[1].split("-")[0])
                    self.send_response(206); self.send_header("Content-Range", f"bytes {start}-{len(body)-1}/{len(body)}")
                else:
                    self.send_response(200)
                chunk = body[start:]
                self.send_header("Content-Length", str(len(chunk))); self.end_headers()
                if outer.flaky:
                    outer.flaky -= 1; self.wfile.write(chunk[:len(chunk)//2]); self.wfile.flush()
                    self.connection.shutdown(2); return
                self.wfile.write(chunk)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Hd)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"


@pytest.fixture
def fake():
    s = FakeServer(); yield s; s.srv.shutdown()


def bin_dep(fake, sha=None):
    return deps.Dep("faketool", "1.0", (deps.File(fake.base + "/bin", sha or H(PAYLOAD), len(PAYLOAD), "tool.bin"),), "tool.bin")


def test_progress_and_install(fake, tmp_path):
    seen = []
    p = deps.install(bin_dep(fake), tmp_path, lambda s, pct, m: seen.append(pct), backoff=0)
    assert p.read_bytes() == PAYLOAD and deps.installed(bin_dep(fake), tmp_path)
    assert seen[-1] == 100 and seen == sorted(seen) and len(seen) > 3
    assert not list(tmp_path.rglob("*.part"))


def test_hash_mismatch_fails_closed(fake, tmp_path):
    d = bin_dep(fake, sha="0" * 64)
    with pytest.raises(deps.HashMismatch):
        deps.install(d, tmp_path, backoff=0)
    assert fake.hits == 1                                  # no retry on bad bytes
    assert not deps.installed(d, tmp_path) and not [f for f in tmp_path.rglob("*") if f.is_file()]
    assert deps.tool_path("faketool", tmp_path, (d,)) is None


def test_todo_hash_refuses(fake, tmp_path):
    with pytest.raises(deps.DepError):
        deps.install(bin_dep(fake, sha="TODO"), tmp_path)
    assert fake.hits == 0


def test_partial_download_resumes(fake, tmp_path):
    d = bin_dep(fake); target = deps.dep_dir(d, tmp_path) / "tool.bin"
    target.parent.mkdir(parents=True)
    target.with_name("tool.bin.part").write_bytes(PAYLOAD[:1000])   # left over from a killed run
    deps.install(d, tmp_path, backoff=0)
    assert target.read_bytes() == PAYLOAD and fake.ranges == ["bytes=1000-"]


def test_dropped_connection_retries_and_resumes(fake, tmp_path):
    fake.flaky = 1
    deps.install(bin_dep(fake), tmp_path, backoff=0)
    assert fake.ranges[0] is None and fake.ranges[1].startswith("bytes=")
    assert (deps.dep_dir(bin_dep(fake), tmp_path) / "tool.bin").read_bytes() == PAYLOAD


def test_already_installed_skips_network(fake, tmp_path):
    d = bin_dep(fake); deps.install(d, tmp_path, backoff=0); hits = fake.hits
    seen = []
    deps.install(d, tmp_path, lambda *a: seen.append(a))
    assert fake.hits == hits and seen[-1][1] == 100


def test_zip_extract(fake, tmp_path):
    d = deps.Dep("ziptool", "2", (deps.File(fake.base + "/zip", H(ZIP), len(ZIP), "t.zip", {"pkg/bin/tool.exe": "tool.exe"}),), "tool.exe")
    p = deps.install(d, tmp_path, backoff=0)
    assert p.read_bytes() == b"FAKE-EXE" and not (p.parent / "t.zip").exists()


def test_http_404_gives_up(fake, tmp_path):
    d = deps.Dep("x", "1", (deps.File(fake.base + "/nope", H(b""), 0, "x"),), "x")
    with pytest.raises(deps.DepError):
        deps.install(d, tmp_path, retries=3, backoff=0)
    assert fake.hits == 1


def test_real_manifest_is_pinned():
    for d in deps.MANIFEST:
        for f in d.files:
            assert f.url.startswith("https://") and len(f.sha256) == 64 and int(f.sha256, 16) >= 0 and f.size > 0
            assert d.version in f.url or "536b0662742c02347bc0e980a01041f333bce120" in f.url


def test_core_uses_deps_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("TRANSCRIPTAPP_DEPS", str(tmp_path))
    assert core.ytdlp_base_opts() == {}
    for name in ("ffmpeg", "deno"):
        dep = deps.get(name); d = deps.dep_dir(dep); d.mkdir(parents=True)
        (d / dep.exe).write_bytes(b"x"); (d / ".verified").write_text(dep.version)
    assert core.ffmpeg_exe() == str(deps.dep_dir(deps.get("ffmpeg")) / "ffmpeg.exe")
    assert core.ytdlp_base_opts()["js_runtimes"]["deno"]["path"].endswith("deno.exe")


def test_deps_api_requires_token(tmp_path, monkeypatch):
    """Without X-TS-Token, /api/deps and /api/deps/install must 401 over real HTTP."""
    import http.client
    monkeypatch.setattr(deps, "deps_root", lambda: tmp_path)
    monkeypatch.setattr(deps, "STATE", {"state": "idle", "dep": None, "pct": None, "msg": "", "error": None})
    srv = server.serve(0, core.History(tmp_path / "h"))
    port = srv.server_address[1]
    try:
        for method, path in (("GET", "/api/deps"), ("POST", "/api/deps/install")):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            headers = {"Host": f"127.0.0.1:{port}"}
            body = None
            if method == "POST":
                headers["Content-Type"] = "application/json"
                body = b"{}"
            c.request(method, path, body=body, headers=headers)
            assert c.getresponse().status == 401, f"{method} {path}"
            c.close()
    finally:
        srv.shutdown()


def test_server_deps_api(fake, tmp_path, monkeypatch):
    monkeypatch.setattr(deps, "MANIFEST", (bin_dep(fake),))
    monkeypatch.setattr(deps, "deps_root", lambda: tmp_path)
    monkeypatch.setattr(deps, "STATE", {"state": "idle", "dep": None, "pct": None, "msg": "", "error": None})
    srv = server.serve(0, core.History(tmp_path / "h")); base = f"http://127.0.0.1:{srv.server_address[1]}"
    hdr = {"Content-Type": "application/json"}
    hdr[server.TOKEN_HEADER] = server.TOKEN
    def get():
        return json.loads(urllib.request.urlopen(urllib.request.Request(base + "/api/deps", headers=hdr)).read())
    assert get()["deps"]["faketool"]["installed"] is False
    urllib.request.urlopen(urllib.request.Request(base + "/api/deps/install", b"{}", hdr))
    import time
    for _ in range(100):
        if get()["job"]["state"] != "running": break
        time.sleep(0.05)
    j = get(); srv.shutdown()
    assert j["job"]["state"] == "done" and j["deps"]["faketool"]["installed"]


def test_single_data_root(tmp_path, monkeypatch):
    monkeypatch.delenv("TRANSCRIPTAPP_DEPS", raising=False)
    monkeypatch.setenv("TRANSCRIBER_HOME", str(tmp_path))
    assert deps.deps_root() == core.data_dir() == tmp_path
    assert deps.dep_dir(deps.get("deno")).parent.parent == tmp_path / "deps"
    assert core.History().root == tmp_path / "history"
    assert deps.APP_DIR_NAME == "TranscriptStudio"


def test_manifest_has_no_ytdlp_exe():
    assert [d.name for d in deps.MANIFEST] == ["ffmpeg", "deno", "whisper-small"]
    assert not any("yt-dlp" in f.url for d in deps.MANIFEST for f in d.files)


def test_history_migrates_old_dir(tmp_path):
    old = tmp_path / "transcripts"; old.mkdir(); (old / "abcdef012345.json").write_text("{}")
    h = core.History(tmp_path)
    assert (tmp_path / "history" / "abcdef012345.json").exists() and not old.exists()


def test_history_migration_never_overwrites(tmp_path):
    (tmp_path / "transcripts").mkdir(); (tmp_path / "transcripts" / "a.json").write_text("old")
    (tmp_path / "history").mkdir(); (tmp_path / "history" / "b.json").write_text("new")
    core.History(tmp_path)
    assert (tmp_path / "transcripts" / "a.json").read_text() == "old"
    assert sorted(p.name for p in (tmp_path / "history").iterdir()) == ["b.json"]


def test_install_state_reports_size_then_eta(fake, tmp_path, monkeypatch):
    import time
    monkeypatch.setattr(deps, "STATE", dict(deps.STATE, state="idle"))
    clock = iter(range(0, 10_000, 1))                  # each progress sample advances 1 "second"
    monkeypatch.setattr(deps.time, "monotonic", lambda: next(clock))
    d = bin_dep(fake)
    st = deps.start_install(tmp_path, (d,), backoff=0)
    assert st["total_bytes"] == len(PAYLOAD) and st["eta_s"] is None   # size known, no estimate yet
    for _ in range(200):
        if deps.STATE["state"] != "running": break
        time.sleep(0.02)
    s = deps.STATE
    assert s["state"] == "done" and s["done_bytes"] == len(PAYLOAD) and s["bps"] > 0 and s["eta_s"] == 0


def test_install_skips_already_installed_in_total(fake, tmp_path, monkeypatch):
    monkeypatch.setattr(deps, "STATE", dict(deps.STATE, state="idle"))
    d = bin_dep(fake); deps.install(d, tmp_path, backoff=0)
    st = deps.start_install(tmp_path, (d,))
    assert st["total_bytes"] == 0
