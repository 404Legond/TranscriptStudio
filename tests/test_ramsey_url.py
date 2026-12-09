"""Ramsey link acceptance: ramseyclassroom.com (SPA hash links) in core, the UI JS, and main.open_ramsey."""
import json, re, shutil, subprocess, sys, types
from pathlib import Path
import pytest
from transcriber import core

APP_JS = (Path(__file__).parent.parent / "transcriber" / "ui" / "app.js").read_text(encoding="utf-8")
CLASSROOM = "https://www.ramseyclassroom.com/#/enrollment/3039202/modules/2428124/item/69603304"
GOOD = [CLASSROOM, "https://ramseyclassroom.com/#/x", "https://learn.ramseyclassroom.com/a", "  " + CLASSROOM + "  ",
        "https://www.ramseysolutions.com/x", "https://ramseyplus.com/a", "https://app.financialpeace.com/b",
        "https://WWW.RamseyClassroom.com/#/enrollment/1"]
BAD = ["https://ramseyclassroom.com.evil.io/#/x", "https://evilramseyclassroom.com/", "https://ramseyclassroom.evil.com/",
       "javascript://www.ramseyclassroom.com/%0aalert(1)", "ftp://www.ramseyclassroom.com/", "https://u:p@www.ramseyclassroom.com/",
       "www.ramseyclassroom.com/#/x", "", "not a url", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"]


@pytest.mark.parametrize("u", GOOD)
def test_core_accepts(u):
    assert core.is_ramsey_url(u)


@pytest.mark.parametrize("u", BAD + [None])
def test_core_rejects(u):
    assert not core.is_ramsey_url(u)


def test_js_hosts_match_core():
    hosts = json.loads(re.search(r"const RAMSEY_HOSTS = (\[[^\]]*\]);", APP_JS).group(1).replace("'", '"'))
    assert tuple(hosts) == core.RAMSEY_HOSTS


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_js_isramsey_matches_core():
    src = re.search(r"const RAMSEY_HOSTS = .*?\n(function isRamsey\(u\).*?\n.*?\n)", APP_JS, re.S)
    js = re.search(r"const RAMSEY_HOSTS = [^\n]*\n", APP_JS).group(0) + src.group(1)
    js += f"process.stdout.write(JSON.stringify({json.dumps(GOOD + BAD)}.map(u => isRamsey(u.trim()))));"
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert out == [True] * len(GOOD) + [False] * len(BAD)


def test_ui_placeholder_and_inline_error():
    assert "https://www.ramseyclassroom.com/#/enrollment/" in APP_JS
    assert "BAD_LINK[src]" in APP_JS and "err(BAD_LINK[src])" in APP_JS
    # the button is only disabled for empty input / busy, never for an unrecognized link
    v = re.search(r"function valid\(\) \{(.*?)\n", APP_JS).group(1)
    assert "!linkOk()" not in v.split(";")[1]


def test_open_ramsey_keeps_hash(monkeypatch):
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
    from transcriber import main
    api = main.Api(0)
    assert api.open_ramsey("  " + CLASSROOM + "\n") == {"ok": True}
    assert created["url"] == CLASSROOM
    assert "error" in api.open_ramsey("https://ramseyclassroom.com.evil.io/#/x")
    sys.modules.pop("transcriber.main", None)
