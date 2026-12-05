"""The local web server: the canvas, the node palette, runs and saved graphs."""

from __future__ import annotations

import ipaddress
import json
import re
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .engine import Engine, GraphError, export_script
from .registry import Registry

STATIC = Path(__file__).parent / "static"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
NAME = re.compile(r"^[\w.-]{1,80}$")


def local_host(hostport: str) -> bool:
    """Whether a Host header names this machine by "localhost" or an IP address.

    DNS rebinding (a page on evil.example pointing its own name at 127.0.0.1
    to read kenryu as if same-origin) always needs a domain name, so those
    requests are refused while IP addresses, LAN ones included, still work.
    """
    host = hostport.strip()
    if host.startswith("["):  # [::1]:8650
        host = host[1:].split("]", 1)[0]
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    host = host.rstrip(".")
    if host.lower() == "localhost":
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def cross_site(headers, host: str) -> bool:
    """Whether a browser marked the request as coming from another site's page.

    Any page open in the browser can POST to 127.0.0.1:8650 without a CORS
    preflight (a form, or fetch with text/plain), which would run your node
    functions or overwrite a saved graph. Requests without either header
    (curl, scripts, kenkyu's own server calls) are let through: only browsers
    carry other sites' pages. The same rules as kenkyu's server.Guard.
    """
    site = headers.get("Sec-Fetch-Site")
    if site in ("same-origin", "none"):
        return False
    if site in ("same-site", "cross-site"):
        return True
    origin = headers.get("Origin")  # older browsers send no Sec-Fetch-Site
    if not origin:
        return False
    netloc = urlsplit(origin).netloc  # "null" (sandboxed frames, file://) has none
    return not netloc or netloc.lower() != host.lower()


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

        def allowed(self, changes: bool) -> bool:
            host = self.headers.get("Host", "")
            if not local_host(host):
                self.send(421, "kenryu only answers to localhost or an IP address", "text/plain")
                return False
            if changes and cross_site(self.headers, host):
                self.json({"error": "cross-site request refused"}, 403)
                return False
            return True

        def do_GET(self):
            if not self.allowed(changes=False):
                return
            path = self.path.split("?")[0]
            if path == "/":
                path = "/index.html"
            if path == "/api/info":
                from . import KENKYU_PROTOCOL, __version__

                return self.json({"name": "kenryu", "version": __version__, "kenkyu": KENKYU_PROTOCOL,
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
            if not self.allowed(changes=True):
                return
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
