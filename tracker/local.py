"""Run the game tracker on this machine, with no AWS involved.

    TRACKER_TOKEN=dev uv run python tracker/local.py [port]

Then open http://localhost:8000/dev/ for the list of games.
"""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

os.environ.setdefault("TRACKER_TOKEN", "dev")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from handler import handler  # noqa: E402


class LocalHandler(BaseHTTPRequestHandler):
    def _serve(self, method: str) -> None:
        length: int = int(self.headers.get("content-length") or 0)
        event = {
            "requestContext": {"http": {"method": method}},
            "rawPath": self.path.split("?")[0],
            "body": self.rfile.read(length).decode("utf-8") if length else None,
        }
        response = handler(event)
        body: bytes = response["body"].encode("utf-8")
        self.send_response(response["statusCode"])
        for name, value in response["headers"].items():
            self.send_header(name, value)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._serve("GET")

    def do_POST(self) -> None:
        self._serve("POST")

    def log_message(self, format: str, *args: object) -> None:
        print(json.dumps({"request": format % args}))


if __name__ == "__main__":
    port: int = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    print(f"http://localhost:{port}/{os.environ['TRACKER_TOKEN']}/")
    HTTPServer(("127.0.0.1", port), LocalHandler).serve_forever()
