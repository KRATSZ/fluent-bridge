"""Loopback-only view of sanitized replays and an optional local telemetry export."""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from ..evidence.build_evidence_manifest import check_replay_evidence
from ..sandbox.oem_validation import read_oem_validation
from ..sandbox.public_data import RUN_IDS, SAMPLE_DATA_DIR, compact, public_live_state, read_public

DEFAULT_DATA = Path(__file__).resolve().parents[2] / "sandbox/data"
ALIASES = dict(zip(("m2", "m3", "island"), RUN_IDS))


def collect_live_state(live_state_path: Path | None = None, *, archive: Path | None = None) -> dict:
    """Never infer connectivity from an old snapshot or execute a probe."""
    if live_state_path is not None:
        try:
            path = live_state_path
            if not path.is_symlink() and path.is_file() and path.stat().st_size <= 65536:
                return public_live_state(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, TypeError, ValueError, OverflowError, RecursionError):
            pass
    state = read_public(archive or SAMPLE_DATA_DIR / "live_state.json")
    if (state.get("connected") is not False or state.get("source_mode") != "archive_fallback"
            or state.get("readonly_guaranteed") is not True):
        raise ValueError("Invalid offline fallback")
    return state


class ReadOnlyHandler(BaseHTTPRequestHandler):
    """Serve a fixed set of already checked resources. No filesystem routing."""

    def log_message(self, *args):
        pass

    def respond(self, status: int, body: bytes = b"", mime: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-D28-Sandbox", "readonly")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; "
                         "connect-src 'self'; img-src 'self' data:; media-src 'none'; "
                         "frame-ancestors 'none'; base-uri 'none'; style-src 'self' 'unsafe-inline'; "
                         "script-src 'self' 'sha256-Zz2qq18b69STvcm9dA6eD1lBCUa3PXASCxiszlAGeMY='")
        if status == 405:
            self.send_header("Allow", "GET, HEAD")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def __getattr__(self, name: str):
        if name.startswith("do_"):
            return lambda: self.respond(405, b'{"error":"Read only"}')
        raise AttributeError(name)

    def do_GET(self):
        try:
            route = unquote(urlsplit(self.path).path, errors="strict")
            result = self.lookup(route)
        except (ValueError, TypeError, KeyError, OSError):
            self.respond(400, b'{"error":"Unavailable"}')
            return
        if result is None:
            self.respond(404, b'{"error":"Not found"}')
        else:
            self.respond(200, *result)

    do_HEAD = do_GET


def create_readonly_handler(*, bundles_dir: Path = DEFAULT_DATA / "real_sync",
                            live_state_path: Path | None = None):
    """Serve only the documented public run IDs, even if other files are present."""
    base = bundles_dir.parent
    if bundles_dir.is_symlink() or base.is_symlink():
        raise ValueError("Linked data directories are not supported")
    routes = {"/api/health": {"status": "ok", "readonly_guaranteed": True},
              "/api/runs": read_public(bundles_dir / "index.json"),
              "/api/oem_validation": read_oem_validation(base / "oem_validation.json")}
    for run in RUN_IDS:
        record = read_public(bundles_dir / f"{run}.json")
        if record["id"] != run:
            raise ValueError("Mismatched replay")
        check_replay_evidence(record)
        routes["/api/runs/" + run] = record
    for alias, run in ALIASES.items():
        routes["/api/runs/" + alias] = routes["/api/runs/" + run]
    resources = {path: compact(data).encode() for path, data in routes.items()}
    archive = base / "live_state.json"
    collect_live_state(archive=archive)

    class BridgeHandler(ReadOnlyHandler):
        def lookup(self, route):
            if route == "/api/live_state":
                return (compact(collect_live_state(live_state_path, archive=archive)).encode(),)
            if route in resources:
                return (resources[route],)
            return None

    return BridgeHandler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-file", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if args.once:
        print(compact(collect_live_state(args.state_file)))
        return
    handler = create_readonly_handler(live_state_path=args.state_file)
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
