#!/usr/bin/env python3
"""Local read-only dashboard server — stdlib http.server, bound to 127.0.0.1.

Serves the built frontend (frontend/dist) plus a tiny JSON API:
  GET  /api/state                         -> full dashboard state (state.json)
  GET  /api/pie-series?pie=ID&win=WIN     -> per-holding basket series (on demand)
  POST /api/refresh                       -> run the hourly pipeline now
Never places orders; read-only by design.
"""
import json
import os
import signal
import sys
import time
import urllib.parse
from contextlib import closing
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from db import connect, load_config  # noqa: E402
import compute  # noqa: E402
import pipeline  # noqa: E402

cfg = load_config()

# (pie_id, win) -> (ts, payload); snapshots update hourly so 5 min stays accurate
_PIE_SERIES_CACHE: dict = {}
PIE_SERIES_CACHE_TTL = 300
DIST = os.path.join(os.path.dirname(HERE), "frontend", "dist")

_PLACEHOLDER = (
    "<!doctype html><meta charset=utf8><title>Sector Radar</title>"
    "<body style='background:#0b141d;color:#e6edf3;font-family:sans-serif;padding:40px'>"
    "<h2>Sector Radar backend is up.</h2><p>Frontend not built yet — run "
    "<code>npm run build</code> in <code>frontend/</code>.</p></body>"
)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=DIST if os.path.isdir(DIST) else None, **kwargs)

    def _send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/api/state":
            try:
                sp = cfg["state_cache"]
                if not os.path.exists(sp):
                    with closing(connect(cfg["db_path"])) as con:
                        compute.write_state(cfg, con)
                with open(sp) as f:
                    self._send_json(json.load(f))
            except Exception as e:  # noqa: BLE001
                self._send_json({"error": str(e)}, 500)
        elif path == "/api/sector-flow":
            qs = urllib.parse.parse_qs(parsed.query)
            sym = (qs.get("sym") or [""])[0]
            if not sym:
                self._send_json({"error": "bad sym"}, 400)
                return
            rng = (qs.get("range") or ["6mo"])[0]
            n = {"1mo": 22, "3mo": 66, "6mo": 126, "1y": 252}.get(rng, 126)
            try:
                import marketdata as md
                self._send_json(md.sector_flow(sym, n, rng) or {"error": "no data"})
            except Exception as e:  # noqa: BLE001
                self._send_json({"error": str(e)}, 500)
        elif path == "/api/pie-series":
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                pie_id = int(qs.get("pie", ["0"])[0])
            except ValueError:
                self._send_json({"error": "bad pie"}, 400)
                return
            win = qs.get("win", ["1D"])[0]
            if win not in compute.WINDOW_BARS:
                self._send_json({"error": "bad window"}, 400)
                return
            key = (pie_id, win)
            hit = _PIE_SERIES_CACHE.get(key)
            if hit and time.time() - hit[0] < PIE_SERIES_CACHE_TTL:
                self._send_json(hit[1])
                return
            try:
                with closing(connect(cfg["db_path"])) as con:
                    payload = compute.build_pie_series(cfg, con, pie_id, win)
                _PIE_SERIES_CACHE[key] = (time.time(), payload)
                self._send_json(payload)
            except Exception as e:  # noqa: BLE001
                self._send_json({"error": str(e)}, 500)
        elif path in ("/", "/index.html") and not os.path.isdir(DIST):
            body = _PLACEHOLDER.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            super().do_GET()

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path == "/api/refresh":
            try:
                rc = pipeline.main()
                self._send_json({"ok": rc == 0, "exit": rc})
            except Exception as e:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(e)}, 500)
        else:
            self._send_json({"error": "not found"}, 404)

    def send_response(self, code, message=None):
        super().send_response(code, message)
        # local live dashboard: never let the webview cache HTML/JS between rebuilds
        self.send_header("Cache-Control", "no-store")

    def log_message(self, fmt, *args):  # quiet
        pass


def main():
    host = cfg["server"]["host"]
    port = cfg["server"]["port"]
    signal.signal(signal.SIGHUP, signal.SIG_IGN)  # survive a transient parent shell exiting
    try:
        srv = ThreadingHTTPServer((host, port), Handler)
    except OSError as e:
        print(f"sector-radar: cannot bind {host}:{port} ({e}) — another instance likely running", flush=True)
        sys.exit(1)
    try:
        print(f"sector-radar serving http://{host}:{port} (dist={DIST})", flush=True)
    except BrokenPipeError:
        pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()