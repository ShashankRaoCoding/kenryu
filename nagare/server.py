"""The local web server: the canvas, the node palette, runs and saved graphs."""

from __future__ import annotations

import json
import re
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .engine import Engine, GraphError, export_script
from .registry import Registry

STATIC = Path(__file__).parent / "static"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
NAME = re.compile(r"^[\w.-]{1,80}$")


class App:
    def __init__(self, folder: str | Path, graphs: str | Path | None = None):
        self.registry = Registry(folder)
        self.engine = Engine(self.registry)
        self.graphs = Path(graphs) if graphs else self.registry.folder / "graphs"
        self.lock = threading.Lock()  # one run at a time keeps the cache simple


def handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # quiet
            pass

        def send(self, status: int, body: bytes | str, ctype: str = "application/json") -> None:
            data = body.encode() if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def json(self, value, status: int = 200) -> None:
            self.send(status, json.dumps(value, default=str))

        def body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/":
                path = "/index.html"
            if path == "/api/info":
                from . import KENKYU_PROTOCOL, __version__

                return self.json({"name": "nagare", "version": __version__, "kenkyu": KENKYU_PROTOCOL,
                                  "folder": str(app.registry.folder)})
            if path == "/api/nodes":
                return self.json(app.registry.specs())
            if path == "/api/graphs":
                names = sorted(p.stem for p in app.graphs.glob("*.json")) if app.graphs.exists() else []
                return self.json(names)
            if path.startswith("/api/graphs/"):
                name = path.rsplit("/", 1)[1]
                f = app.graphs / f"{name}.json"
                if not NAME.match(name) or not f.exists():
                    return self.json({"error": "no such graph"}, 404)
                return self.send(200, f.read_bytes())
            f = (STATIC / path.lstrip("/")).resolve()
            if not str(f).startswith(str(STATIC.resolve())) or not f.is_file():
                return self.send(404, "not found", "text/plain")
            self.send(200, f.read_bytes(), TYPES.get(f.suffix, "application/octet-stream"))

        def do_POST(self):
            path = self.path.split("?")[0]
            try:
                data = self.body()
            except json.JSONDecodeError:
                return self.json({"error": "bad JSON"}, 400)
            if path == "/api/run":
                with app.lock:
                    try:
                        dpi = min(max(int(data.get("dpi") or 110), 50), 600)
                        return self.json({"results": app.engine.run(data["graph"], data.get("target"), dpi)})
                    except (GraphError, KeyError, TypeError, ValueError) as e:
                        return self.json({"error": str(e)}, 400)
            if path == "/api/export":
                try:
                    return self.send(200, export_script(data["graph"], app.registry), "text/x-python; charset=utf-8")
                except GraphError as e:
                    return self.json({"error": str(e)}, 400)
            if path.startswith("/api/graphs/"):
                name = path.rsplit("/", 1)[1]
                if not NAME.match(name):
                    return self.json({"error": "use letters, digits, - _ and ."}, 400)
                app.graphs.mkdir(parents=True, exist_ok=True)
                (app.graphs / f"{name}.json").write_text(json.dumps(data, indent=1))
                return self.json({"saved": name})
            self.json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    return Handler


def serve(folder: str | Path, port: int = 8650, graphs: str | Path | None = None, host: str = "127.0.0.1"):
    app = App(folder, graphs)
    app.registry.refresh()
    httpd = ThreadingHTTPServer((host, port), handler(app))
    return app, httpd
