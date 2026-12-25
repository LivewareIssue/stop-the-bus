"""Run the game tracker on this machine, with no AWS involved.

    TRACKER_TOKEN=dev uv run python tracker/local.py [port]

Then open http://localhost:8000/dev/ for the list of games.

Games and accounts are kept in one file, `card-games-data/games.db` in your home folder, or
wherever GAME_FILE says. A copy is made beside it every day, in `backups`.
"""

import json
import os
import sys
import time
import traceback
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

os.environ.setdefault("TRACKER_TOKEN", "dev")
os.environ.setdefault("GAME_FILE", str(Path.home() / "card-games-data" / "games.db"))
GAME_FILE: Path = Path(os.environ["GAME_FILE"])
GAME_FILE.parent.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(Path(__file__).resolve().parent))

import upkeep  # noqa: E402
from handler import handler  # noqa: E402

UPKEEP_SECONDS: int = 60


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


class LocalServer(HTTPServer):
    """Answers one request at a time, and looks after the database in between."""

    upkeep_due: float = 0
    checked: date | None = None

    def service_actions(self) -> None:
        if time.monotonic() < self.upkeep_due:
            return
        self.upkeep_due = time.monotonic() + UPKEEP_SECONDS
        try:
            upkeep.tidy()
            today: date = date.today()
            if self.checked != today:
                upkeep.check()
                upkeep.back_up(GAME_FILE.parent / "backups", today)
                self.checked = today
        except Exception:  # The games carry on, and it tries again in a minute
            traceback.print_exc()


if __name__ == "__main__":
    port: int = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    print(f"http://localhost:{port}/{os.environ['TRACKER_TOKEN']}/")
    print(f"Games and accounts are kept in {GAME_FILE}")
    LocalServer(("127.0.0.1", port), LocalHandler).serve_forever()
