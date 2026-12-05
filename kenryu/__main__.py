"""python -m kenryu [nodes-folder] [--port 8650]"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import webbrowser
from pathlib import Path


def _exit_when_stdin_closes() -> None:
    """kenkyu starts kenryu with a pipe on stdin and never writes to it.

    When kenkyu stops, for any reason, the pipe closes and this read returns,
    so kenryu never outlives the app that started it.
    """
    try:
        while sys.stdin.buffer.read(4096):
            pass
    except (OSError, ValueError):
        pass
    os._exit(0)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="kenryu", description="A node editor for your Python functions.")
    ap.add_argument("folder", nargs="?", default=".", help="folder of .py files whose functions become nodes")
    ap.add_argument("--port", type=int, default=8650, help="0 picks any free port")
    ap.add_argument("--graphs", help="where graphs are saved (default: FOLDER/graphs)")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--kenkyu", action="store_true",
                    help="run inside kenkyu: no browser, print the address once ready, stop when stdin closes")
    args = ap.parse_args(argv)

    try:  # figures are drawn off-screen and sent to the browser
        import matplotlib

        matplotlib.use("Agg")
    except ImportError:
        pass

    from .server import serve

    folder = Path(args.folder)
    if not folder.is_dir():
        print(f"kenryu: {folder} is not a folder", file=sys.stderr)
        return 2
    app, httpd = serve(folder, args.port, args.graphs)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    for f, err in app.registry.errors.items():
        print(f"  could not load {f}: {err}", file=sys.stderr)
    if args.kenkyu:
        threading.Thread(target=_exit_when_stdin_closes, daemon=True).start()
        print(f"kenryu: ready {url}", flush=True)
    else:
        print(f"kenryu: {len(app.registry.types)} nodes from {app.registry.folder}")
        print(f"kenryu: open {url}  (Ctrl-C to stop)")
        if not args.no_browser:
            webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
