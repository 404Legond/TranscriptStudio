"""Screenshot harness (not a pytest test). Serves the UI over a temp History seeded with FIXTURE
transcripts from tests/fixtures, then captures states with headless Chromium via playwright."""
import json, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1]))
from transcriber import core, server, deps

# Stub deps (no real downloads during screenshots). Values are FIXTURE values, not measurements.
DEPS_READY = {"ffmpeg": {"installed": True}, "deno": {"installed": True}, "model": {"installed": True}}
DEPS_MISSING = {"ffmpeg": {"installed": True}, "deno": {"installed": True}, "model": {"installed": False}}
deps_now = {"v": DEPS_READY}
deps.status = lambda *a, **k: deps_now["v"]
deps.start_install = lambda *a, **k: {"ok": True}
from playwright.sync_api import sync_playwright

import os
os.environ.pop("OPENAI_API_KEY", None)   # screenshots show the default (no key) state
FIX = Path(__file__).parent / "fixtures"
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/workspace/ui-shots/transcript"); OUT.mkdir(parents=True, exist_ok=True)
tmp = Path(tempfile.mkdtemp()); hist = core.History(tmp)
srv = server.serve(0, hist); base = f"http://127.0.0.1:{srv.server_address[1]}/"
errors = []
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
    pg = b.new_page(viewport={"width": 1240, "height": 820})
    pg.on("console", lambda m: m.type == "error" and errors.append(m.text)); pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(base); pg.wait_for_timeout(400); pg.screenshot(path=OUT / "1-empty.png")
    for f in ("transcript_fixture_ramsey.json", "transcript_fixture.json"):
        hist.save(core.Transcript.from_dict(json.loads((FIX / f).read_text("utf-8"))))
    pg.goto(base); pg.wait_for_timeout(400); pg.fill("#url", "https://www.youtube.com/watch?v=FIXTURE0001")
    pg.screenshot(path=OUT / "5-history.png")
    pg.click("#hist .hi >> nth=0"); pg.wait_for_selector("#tText p"); pg.screenshot(path=OUT / "2-reader-timestamps-on.png")
    pg.uncheck("#stamps"); pg.wait_for_timeout(150); pg.screenshot(path=OUT / "3-reader-timestamps-off.png")
    pg.check("#stamps"); pg.fill("#q", "budget"); pg.press("#q", "Enter"); pg.wait_for_timeout(400)
    pg.screenshot(path=OUT / "4-search-active.png")
    assert pg.locator("mark").count() >= 4 and pg.locator("mark.cur").count() == 1
    assert pg.locator("#tText b").count() == 0  # fixture's <b>tags</b> stayed text
    assert "2 of" in pg.inner_text("#cnt"), pg.inner_text("#cnt")
    pg.click("#hist .hi >> nth=1"); pg.locator("#tTitle", has_text="Ramsey").wait_for(); pg.screenshot(path=OUT / "6-reader-ramsey-whisper-engine.png")
    print("meta:", pg.inner_text("#tMeta"))
    # Ramsey stop notices: every reason + an unknown/hostile one render as plain text.
    for r, want in [("drm", "copy-protected"), ("drm_unknown", "couldn't confirm"), ("unknown_player", "can't be checked"),
                    ("no_capture", "can't capture"), ("no_media", "No video found"), ("not_playing", "Press play"),
                    ("<img src=x>", "can't be transcribed right now"), (None, "can't be transcribed right now")]:
        pg.click("#newBtn"); pg.evaluate("r => window.showRamseyStop(r)", r)
        t = pg.inner_text("#err"); assert want in t and t.endswith("Nothing was recorded."), (r, t)
        assert pg.locator("#err img").count() == 0
    pg.click("#hist .hi >> nth=0"); pg.locator("#tTitle", has_text="Sample").wait_for()
    pg.evaluate("window.showRamseyStop('drm_unknown')")
    assert pg.locator("#sRA.on").count() == 1 and pg.is_visible("#vHome") and pg.is_visible("#err")
    pg.click("#sYT"); assert not pg.is_visible("#err"), "stop notice leaked onto YouTube tab"
    pg.click("#sRA"); assert "couldn't confirm" in pg.inner_text("#err")
    assert "Sign in to your Ramsey account in the window that opens" in pg.inner_text("#hint")
    assert not pg.is_visible("#oaiWrap")
    pg.screenshot(path=OUT / "7-ramsey-stop-notice.png")
    pg.click("#sYT"); pg.fill("#url", "")
    # Disabled button contrast >= 4.5:1
    ratio = pg.evaluate("""() => { const b = document.getElementById('goBtn'), cs = getComputedStyle(b);
      const p = c => c.match(/\\d+(\\.\\d+)?/g).slice(0,3).map(Number).map(v => { v/=255; return v<=.03928? v/12.92 : ((v+.055)/1.055)**2.4; });
      const L = a => .2126*a[0] + .7152*a[1] + .0722*a[2]; const a = L(p(cs.color)), z = L(p(cs.backgroundColor));
      return [b.disabled, (Math.max(a,z)+.05)/(Math.min(a,z)+.05)]; }""")
    assert ratio[0] and ratio[1] >= 4.5, ratio; print("disabled contrast", round(ratio[1], 2))
    # First-run setup screen with a stubbed, running FIXTURE job.
    deps_now["v"] = DEPS_MISSING
    deps.STATE.update(state="running", dep="model", pct=40.0, msg="FIXTURE: downloading speech model",
                      total_bytes=500_000_000, done_bytes=200_000_000, bps=None, eta_s=150, error=None)
    pg.goto(base); pg.wait_for_timeout(900)
    t = pg.inner_text("#pmsg"); assert "200 MB of 500 MB · about 3 min left" in t, t
    assert pg.inner_text("#pstep") == "Preparing speech model, one-time" and pg.is_visible("#setupCancel")
    pg.screenshot(path=OUT / "8-setup.png")
    deps.STATE.update(state="error", error="<b>FIXTURE error</b>"); pg.wait_for_timeout(900)
    e = pg.inner_text("#err"); assert "<b>FIXTURE error</b>" in e and pg.locator("#err b").count() == 0, e
    assert pg.is_visible("#setupRetry") and not pg.is_visible("#setupCancel") and pg.is_disabled("#goBtn")
    pg.screenshot(path=OUT / "9-setup-failed-retry.png")
    # OpenAI option only with a configured key (flag only; FIXTURE value, never sent to the page)
    os.environ["OPENAI_API_KEY"] = "FIXTURE-not-a-key"; deps_now["v"] = DEPS_READY; deps.STATE.update(state="idle")
    pg.goto(base); pg.wait_for_timeout(500)
    assert pg.is_visible("#oaiWrap") and "sends audio to OpenAI, off-device" in pg.inner_text("#oaiWrap")
    assert "FIXTURE-not-a-key" not in pg.content()
    pg.screenshot(path=OUT / "10-openai-option-with-key.png"); os.environ.pop("OPENAI_API_KEY")
    b.close()
srv.shutdown(); print("errors:", errors); sys.exit(1 if errors else 0)
