"""AP Classroom link acceptance: apclassroom.collegeboard.org (+subdomains), keep query, inline error."""
import json, re, shutil, subprocess, sys, types
from pathlib import Path
import pytest
from transcriber import core, collegeboard as cb

APP_JS = (Path(__file__).parent.parent / "transcriber" / "ui" / "app.js").read_text(encoding="utf-8")
EXAMPLE = "https://apclassroom.collegeboard.org/30/home?apd=xgp6tmvhlm&unit=2"
GOOD = [EXAMPLE, "https://apclassroom.collegeboard.org/30/home",
        "https://www.apclassroom.collegeboard.org/1/home?apd=abcdefghij",
        "  " + EXAMPLE + "  ",
        "http://apclassroom.collegeboard.org/30/home?apd=xgp6tmvhlm&unit=2",
        "https://APCLASSROOM.COLLEGEBOARD.ORG/30/home?apd=xgp6tmvhlm",
        "https://preview.apclassroom.collegeboard.org/30/home#section"]
BAD = ["https://apclassroom.collegeboard.org.evil.io/30/home?apd=xgp6tmvhlm",
       "https://evilapclassroom.collegeboard.org/",
       "https://collegeboard.org/30/home",
       "https://account.collegeboard.org/login",
       "https://myap.collegeboard.org/30/home",
       "javascript://apclassroom.collegeboard.org/%0aalert(1)",
       "ftp://apclassroom.collegeboard.org/",
       "https://u:p@apclassroom.collegeboard.org/30/home",
       "apclassroom.collegeboard.org/30/home",
       "", "not a url", "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
       "https://www.ramseyclassroom.com/#/enrollment/1"]


@pytest.mark.parametrize("u", GOOD)
def test_core_accepts(u):
    assert core.is_collegeboard_url(u)


@pytest.mark.parametrize("u", BAD + [None])
def test_core_rejects(u):
    assert not core.is_collegeboard_url(u)


def test_js_hosts_match_core():
    hosts = json.loads(re.search(r"const COLLEGEBOARD_HOSTS = (\[[^\]]*\]);", APP_JS).group(1).replace("'", '"'))
    assert tuple(hosts) == core.COLLEGEBOARD_HOSTS


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_js_iscollegeboard_matches_core():
    src = re.search(r"const COLLEGEBOARD_HOSTS = .*?\n(function isCollegeBoard\(u\).*?\n.*?\n)", APP_JS, re.S)
    js = re.search(r"const COLLEGEBOARD_HOSTS = [^\n]*\n", APP_JS).group(0) + src.group(1)
    js += f"process.stdout.write(JSON.stringify({json.dumps(GOOD + BAD)}.map(u => isCollegeBoard(u.trim()))));"
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert out == [True] * len(GOOD) + [False] * len(BAD)


def test_ui_placeholder_and_inline_error():
    assert "https://apclassroom.collegeboard.org/30/home?apd=" in APP_JS
    assert "BAD_LINK[src]" in APP_JS and "err(BAD_LINK[src])" in APP_JS
    v = re.search(r"function valid\(\) \{(.*?)\n", APP_JS).group(1)
    assert "!linkOk()" not in v.split(";")[1]


def test_open_collegeboard_keeps_query(monkeypatch):
    created = {}

    class Ev:
        def __iadd__(self, f): return self

    class Win:
        events = types.SimpleNamespace(loaded=Ev(), before_load=Ev())
        def evaluate_js(self, js): pass

    fake = types.ModuleType("webview")
    fake.windows = [Win()]
    fake.create_window = lambda title, url, **k: created.setdefault("url", url) and Win()
    monkeypatch.setitem(sys.modules, "webview", fake)
    sys.modules.pop("transcriber.main", None)
    import transcriber
    if hasattr(transcriber, "main"):
        del transcriber.main
    from transcriber import main
    api = main.Api(0)
    assert api.open_collegeboard("  " + EXAMPLE + "\n") == {"ok": True}
    assert created["url"] == EXAMPLE
    assert "error" in api.open_collegeboard("https://apclassroom.collegeboard.org.evil.io/x")
    sys.modules.pop("transcriber.main", None)
    if hasattr(transcriber, "main"):
        del transcriber.main


def test_clean_url_keeps_apd_and_unit_drops_other_query():
    u = "https://apclassroom.collegeboard.org/30/home?apd=xgp6tmvhlm&unit=2&foo=session#x"
    assert core.clean_url(u) == "https://apclassroom.collegeboard.org/30/home?apd=xgp6tmvhlm&unit=2"
    assert cb.apd_of(u) == "xgp6tmvhlm" and cb.unit_of(u) == "2" and cb.course_of(u) == "30"
    # unit page, no video
    assert core.clean_url("https://apclassroom.collegeboard.org/30/home?unit=2&x=1") == \
        "https://apclassroom.collegeboard.org/30/home?unit=2"
