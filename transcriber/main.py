"""Desktop entry point: local server + native window (Edge WebView2 on Windows)."""
import webview
from . import server, ramsey, collegeboard, core, updater
import json, urllib.request


class Api:
    def __init__(self, port): self.port, self.rwin, self._rbridge = port, None, None

    def _post(self, path, body):
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", json.dumps(body).encode(), {"Content-Type": "application/json", server.TOKEN_HEADER: server.TOKEN})
        return json.loads(urllib.request.urlopen(r).read())

    def open_ramsey(self, url):
        url = (url or "").strip()   # keep the SPA hash (#/enrollment/...) exactly as pasted
        if not core.is_ramsey_url(url):
            return {"error": "That doesn't look like a Ramsey link."}
        if self.rwin is None:
            self._rbridge = ramsey.Bridge(self._post, server.record_ramsey_decision,
                                          on_job=lambda jid: webview.windows[0].evaluate_js(f"window.trackJob({json.dumps(jid)})"),
                                          on_stop=lambda d: self.ramsey_stop((d or {}).get("reason")))
            self.rwin = webview.create_window("Ramsey — sign in and play your lesson", url, js_api=self._rbridge, width=1200, height=820)
        else:
            self.rwin.load_url(url)
            self.rwin.show()
        ev = self.rwin.events
        if hasattr(ev, "before_load"):   # earliest hook pywebview offers; catches 'encrypted' / EME requests
            ev.before_load += lambda: self.rwin.evaluate_js(ramsey.before_load_js())
        ev.loaded += lambda: self.rwin.evaluate_js(ramsey.CAPTURE_JS)
        return {"ok": True}

    def close_ramsey(self):
        """Close the temporary Ramsey window after its transcript is ready."""
        win = self.rwin
        self.rwin = None
        self._rbridge = None
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        return {"ok": True}

    def open_collegeboard(self, url):
        url = (url or "").strip()   # keep query (apd, unit) and hash exactly as pasted
        if not core.is_collegeboard_url(url):
            return {"error": "That doesn't look like an AP Classroom link."}
        bridge = collegeboard.Bridge(self._post, server.record_collegeboard_decision,
                                     on_job=lambda jid: webview.windows[0].evaluate_js(f"window.trackJob({json.dumps(jid)})"),
                                     on_stop=lambda d: self.collegeboard_stop((d or {}).get("reason")))
        self.cbwin = webview.create_window("AP Classroom — sign in and play your video", url, js_api=bridge, width=1200, height=820)
        ev = self.cbwin.events
        if hasattr(ev, "before_load"):
            ev.before_load += lambda: self.cbwin.evaluate_js(collegeboard.before_load_js())
        ev.loaded += lambda: self.cbwin.evaluate_js(collegeboard.CAPTURE_JS)
        return {"ok": True}

    def collegeboard_stop(self, reason):
        webview.windows[0].evaluate_js(f"window.showCollegeBoardStop({json.dumps(reason if isinstance(reason, str) else None)})")

    def ramsey_stop(self, reason):
        # reason is JSON-encoded; the UI maps it to fixed text (ui/stops.js), unknown -> generic message
        webview.windows[0].evaluate_js(f"window.showRamseyStop({json.dumps(reason if isinstance(reason, str) else None)})")

    def ramsey_drm(self):   # legacy name
        self.ramsey_stop("drm")

    def save_dialog(self, id_, fmt, stamps):
        d = webview.windows[0].create_file_dialog(webview.FOLDER_DIALOG)
        if not d: return None
        server.allow_export_dir(d[0])
        return self._post("/api/export", {"id": id_, "fmt": fmt, "stamps": stamps, "dir": d[0]})

    def reveal(self, path):
        import os, subprocess, sys
        if sys.platform == "win32": subprocess.Popen(["explorer", "/select,", path])

    def share_email(self, path, title):
        import os, sys, urllib.parse, subprocess
        self.reveal(path)  # mailto can't attach; open Explorer with the file selected so it can be dragged in
        webview.windows[0].evaluate_js("void 0")
        os.startfile(f"mailto:?subject={urllib.parse.quote(title)}&body={urllib.parse.quote('Transcript attached: ' + os.path.basename(path))}") if sys.platform == "win32" else None


def main():
    if updater.auto_update():
        return
    core.migrate_legacy_models()
    srv = server.serve()
    port = srv.server_address[1]
    webview.create_window(core.APP_NAME, f"http://127.0.0.1:{port}/", js_api=Api(port), width=1240, height=820, min_size=(900, 600))
    webview.start(private_mode=False, storage_path=str(core.data_dir() / "webview"))


if __name__ == "__main__":
    main()
