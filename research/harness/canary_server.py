"""Local canary HTTP server on 127.0.0.1:8765: logs every request (time, method, path, client,
User-Agent) as JSON lines and answers with a 1×1 transparent PNG. Nothing leaves the machine.

Usage: python canary_server.py <log-file>
"""

from __future__ import annotations

import base64
import json
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from common import CANARY_HOST, CANARY_PORT

PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


def make_handler(log_path: Path) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _log(self) -> None:
            entry = {
                "time": datetime.now().astimezone().isoformat(timespec="seconds"),
                "method": self.command,
                "path": self.path,
                "client": self.client_address[0],
                "user_agent": self.headers.get("User-Agent", ""),
                "referer": self.headers.get("Referer", ""),
            }
            with log_path.open("a", encoding="utf-8") as log:
                log.write(json.dumps(entry, ensure_ascii=False) + "\n")

        def do_GET(self) -> None:  # noqa: N802 (http.server API)
            self._log()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(PIXEL)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(PIXEL)

        def do_HEAD(self) -> None:  # noqa: N802
            self._log()
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass  # our own JSON log only

    return Handler


def main() -> None:
    log_path = Path(sys.argv[1])
    log_path.parent.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((CANARY_HOST, CANARY_PORT), make_handler(log_path))
    server.serve_forever()


if __name__ == "__main__":
    main()
