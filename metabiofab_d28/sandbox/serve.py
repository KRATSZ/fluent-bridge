"""Serve the public D28 sandbox and JSON API on loopback. GET and HEAD only."""

from __future__ import annotations

import argparse
import json
from hashlib import sha256
from http.server import ThreadingHTTPServer
from pathlib import Path

from ..real_sync.live_readonly_bridge import create_readonly_handler
from .build_sandbox import DATA_FILES, REPO_ROOT, WEB_FILES
from .public_data import checked_payload, compact

MIME = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json"}


# Covers every public HTML, script, stylesheet and JSON file, including vendor modules.
# Update only after rechecking the exact release content.
PUBLIC_BUNDLE_SHA256 = "d4ae7a22ece7b6cce89e250e6b6da20495e854ece1a9dce039a3b2dfb88c6ae5"


def bundle_sha256(files: dict) -> str:
    digest = sha256()
    for route, (body, _) in sorted(files.items()):
        digest.update(route.encode("utf-8") + b"\0" + sha256(body).digest())
    return digest.hexdigest()


def create_handler(root: Path = REPO_ROOT, *, readonly_only: bool = True,
                   live_state_path: Path | None = None, public_safe: bool = False):
    """Only the bundled asset allowlist is visible, including when root is a checkout."""
    if not readonly_only:
        raise ValueError("This viewer always runs read-only")
    if public_safe and live_state_path is not None:
        raise ValueError("Public-safe mode cannot expose local telemetry")
    root = root.resolve()
    view = root / "sandbox" if (root / "sandbox").is_dir() else root
    static = {}
    for name in (*WEB_FILES, *("data/" + f for f in DATA_FILES)):
        path = view / name
        if path.resolve() != path or not path.is_file():
            raise ValueError("Missing or linked sandbox file")
        body = path.read_bytes()
        if path.suffix == ".json":
            obj = json.loads(body)
            if checked_payload(obj, name) != obj:
                raise ValueError("Refusing unsanitized sandbox data")
        static["/sandbox/" + name] = (body, MIME[path.suffix])

    if public_safe and bundle_sha256(static) != PUBLIC_BUNDLE_SHA256:
        raise ValueError("Unexpected public viewer content")

    static["/api/assets"] = (compact({
        "public_safe": public_safe, "found_glbs": [], "media_available": {},
        "live_bridge_enabled": False,
    }).encode(), MIME[".json"])
    bridge = create_readonly_handler(bundles_dir=view / "data/real_sync", live_state_path=live_state_path)

    class Viewer(bridge):
        def lookup(self, route):
            if public_safe and route == "/api/live_state":
                return None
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
    parser.add_argument("--public-safe", action="store_true",
                        help="Release files only, no local telemetry, media or live endpoint")
    args = parser.parse_args()
    if args.public_safe and args.state_file:
        parser.error("--state-file is incompatible with --public-safe")
    handler = create_handler(args.root, readonly_only=args.readonly_only, live_state_path=args.state_file,
                             public_safe=args.public_safe)
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
        print(f"http://127.0.0.1:{server.server_port}/sandbox/index.html", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
