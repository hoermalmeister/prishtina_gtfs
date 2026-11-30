"""
Jeden webový proces pro několik GTFS-RT serverů (Render free: 1 služba = 750 h/měsíc).

Každý feed je původní realtime/server.py ze svého repozitáře (Flask aplikace, která
při importu spustí své vlákno se stahováním dat). Hub je načte pod vlastními jmény
a připojí pod cestu /<feed>/…:

  /zadar/trip_updates.pb, /zadar/status, /zadar/trip_updates.json
  /prishtina/trip_updates.pb, /prishtina/status, /prishtina/trip_updates.json
  (vehicle positions jen s TU_ONLY=0)
  /            přehled feedů
  /healthz     proces běží

Odpovědi .pb a .json se posílají komprimované gzipem, pokud to klient umí
(MOTIS/Transitous posílá Accept-Encoding: gzip) – Trip Updates jsou asi 5× menší.

Proměnné prostředí:
  ZADAR_API_KEY        povinné pro Zadar
  FEEDS                které feedy spustit, např. "zadar,prishtina" (výchozí všechny)
  BUILD_INTERVAL       Priština: s mezi stavbou feedů (výchozí zde 20)
  POLL_INTERVAL        Zadar: s mezi dotazy na SIRI (výchozí 30)
  TU_ONLY              1 = jen trip_updates (výchozí zde 1), 0 = i vehicle positions
"""

import gzip
import importlib.util
import os
import sys
import time

from werkzeug.middleware.dispatcher import DispatcherMiddleware
from werkzeug.serving import run_simple
from werkzeug.wrappers import Response

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)

FEEDS = {
    "prishtina": ("Priština – Trafiku Urban", os.path.join(REPO, "realtime", "server.py")),
    "zadar": ("Zadar – Liburnija", os.path.join(HERE, "src", "zadar_gtfs", "realtime", "server.py")),
}

os.environ.setdefault("BUILD_INTERVAL", "20")
os.environ.setdefault("TU_ONLY", "1")            # jen trip_updates; TU_ONLY=0 zapne i vehicle positions
PORT = int(os.environ.get("PORT", "8080"))
GZIP_TYPES = ("application/x-protobuf", "application/json", "text/html")
GZIP_MIN_BYTES = 512


def load(name, path):
    spec = importlib.util.spec_from_file_location(f"feed_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod.app


def gzip_middleware(app):
    def wrapped(environ, start_response):
        if "gzip" not in environ.get("HTTP_ACCEPT_ENCODING", ""):
            return app(environ, start_response)
        captured = {}

        def capture(status, headers, exc_info=None):
            captured["status"], captured["headers"] = status, headers
            return lambda data: None

        body = b"".join(app(environ, capture))
        headers = captured["headers"]
        ctype = next((v for k, v in headers if k.lower() == "content-type"), "")
        already = any(k.lower() == "content-encoding" for k, _ in headers)
        if not already and len(body) >= GZIP_MIN_BYTES and ctype.startswith(GZIP_TYPES):
            body = gzip.compress(body, 6)
            headers = [(k, v) for k, v in headers if k.lower() != "content-length"]
            headers += [("Content-Encoding", "gzip"), ("Content-Length", str(len(body))),
                        ("Vary", "Accept-Encoding")]
        start_response(captured["status"], headers)
        return [body]
    return wrapped


wanted = [f.strip() for f in os.environ.get("FEEDS", ",".join(FEEDS)).split(",") if f.strip()]
mounted, failed = {}, {}
for name in wanted:
    title, path = FEEDS[name]
    try:
        mounted[f"/{name}"] = load(name, path)
        print(f"feed {name} načten z {path}")
    except BaseException as e:  # noqa: BLE001  (SystemExit při chybějícím klíči nesmí shodit ostatní)
        failed[name] = f"{type(e).__name__}: {e}"
        print(f"feed {name} NENAČTEN: {failed[name]}")
STARTED = time.time()


def root(environ, start_response):
    path = environ.get("PATH_INFO", "/")
    if path == "/healthz":
        resp = Response('{"alive": true}', mimetype="application/json")
    elif path == "/":
        items = "".join(
            f"<li><b>{FEEDS[n][0]}</b>: "
            + (" · ".join(f'<a href="/{n}/{p}">{p}</a>' for p in
                          (("trip_updates.pb", "trip_updates.json", "status") if os.environ["TU_ONLY"] == "1"
                           else ("trip_updates.pb", "vehicle_positions.pb", "trip_updates.json", "status")))
               if f"/{n}" in mounted else f"nenačten – {failed.get(n)}")
            + "</li>" for n in wanted)
        resp = Response(f"""<!doctype html><html lang="cs"><meta charset="utf-8"><title>GTFS-RT</title>
<body style="font-family:system-ui;max-width:720px;margin:40px auto;line-height:1.6">
<h1>GTFS-Realtime feedy</h1><ul>{items}</ul>
<p>Běží {int((time.time() - STARTED) / 60)} min.</p></body></html>""", mimetype="text/html")
    else:
        resp = Response("not found", status=404)
    return resp(environ, start_response)


application = gzip_middleware(DispatcherMiddleware(root, mounted))

if __name__ == "__main__":
    run_simple("0.0.0.0", PORT, application, threaded=True, use_reloader=False)
