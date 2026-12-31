"""Serve the public D28 sandbox and JSON API on loopback. GET and HEAD only."""

from __future__ import annotations

import argparse
import json
from http.server import ThreadingHTTPServer
from pathlib import Path

from ..real_sync.live_readonly_bridge import create_readonly_handler
from .build_sandbox import DATA_FILES, REPO_ROOT, WEB_FILES
from .public_data import checked_payload

MIME = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json"}


def create_handler(root: Path = REPO_ROOT, *, readonly_only: bool = True,
                   live_state_path: Path | None = None):
    """Only the bundled asset allowlist is visible, including when root is a checkout."""
    if not readonly_only:
        raise ValueError("This viewer always runs read-only")
    root = root.resolve()
    view = root / "sandbox" if (root / "sandbox").is_dir() else root
    static = {}
    for name in (*WEB_FILES, *("data/" + f for f in DATA_FILES)):
        path = view / name
        if path.resolve() != path or not path.is_file():
            raise ValueError("Missing or linked sandbox file")
        body = path.read_bytes()
        if path.suffix == ".json":
            checked_payload(json.loads(body), name)
        static["/sandbox/" + name] = (body, MIME[path.suffix])

    bridge = create_readonly_handler(bundles_dir=view / "data/real_sync", live_state_path=live_state_path)

    class Viewer(bridge):
        def lookup(self, route):
            if route == "/sandbox/":
                route += "index.html"
            return static.get(route) or super().lookup(route)

        def do_GET(self):
            if self.path in ("/", "/sandbox"):
                self.send_response(302)
                self.send_header("Location", "/sandbox/index.html")
                self.end_headers()
                return
            super().do_GET()

        do_HEAD = do_GET

    return Viewer


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--state-file", type=Path, help="Read a local telemetry export without probing equipment")
    parser.add_argument("--readonly-only", action="store_true", default=True, help="Always enabled")
    args = parser.parse_args()
    handler = create_handler(args.root, readonly_only=args.readonly_only, live_state_path=args.state_file)
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
        print(f"http://127.0.0.1:{server.server_port}/sandbox/index.html", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
