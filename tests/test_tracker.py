import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

os.environ["TRACKER_TOKEN"] = "test-token"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tracker"))

import handler as tracker  # noqa: E402

GAME_FOLDERS = ("play/", "trumps/", "sevens/", "blob/", "whist/", "codenames/")
FOLDERS = (
    "",
    *GAME_FOLDERS,
    "tracker/",
    "blob-tracker/",
    "word-sets/",
    "login/",
    "account/",
    "settings/",
    "avatar/",
)
SCRIPTS = ("room", "tricks", "blob", "avatar", "accounts", "menu")


def request(method: str, path: str, body: object = None) -> dict[str, Any]:
    event: dict[str, Any] = {"requestContext": {"http": {"method": method}}, "rawPath": path}
    if body is not None:
        event["body"] = json.dumps(body)
    return tracker.handler(event)


def advise(body: object) -> tuple[int, dict[str, Any]]:
    response = request("POST", "/test-token/api/advise", body)
    return response["statusCode"], json.loads(response["body"])


def test_pages_are_served_only_with_the_token() -> None:
    for folder in FOLDERS:
        page = request("GET", f"/test-token/{folder}")
        assert "location.replace(to)" not in page["body"], folder
        assert page["statusCode"] == 200, folder
        assert page["headers"]["content-type"].startswith("text/html")
        assert request("GET", f"/wrong-token/{folder}")["statusCode"] == 404

    # Asked for without its last slash, a page has the browser add it. The site must not name an
    # address, because it may be shared under one that it doesn't know
    for path in ("/test-token", "/test-token/trumps"):
        page = request("GET", path)
        assert page["statusCode"] == 200 and "location" not in page["headers"]
        assert page["body"] == tracker.ADD_SLASH and "test-token" not in page["body"]

    assert request("GET", "/")["statusCode"] == 404
    assert request("POST", "/wrong-token/api/advise", {})["statusCode"] == 404
    assert request("GET", "/test-token/api/advise")["statusCode"] == 404
    assert request("GET", "/test-token/nothing/")["statusCode"] == 404


def test_the_package_holds_everything_the_site_loads(tmp_path: Path) -> None:
    import zipfile

    import build

    with zipfile.ZipFile(build.build(tmp_path / "site.zip")) as package:
        packed = set(package.namelist())
    here = Path(build.__file__).parent
    only_for_developers = {"README.md", "build.py", "local.py", "upkeep.py"}
    assert {f.name for f in here.iterdir() if f.is_file()} - only_for_developers <= packed


def test_shared_files_are_served_with_their_types() -> None:
    styles = [request("GET", f"/test-token/assets/{name}.css") for name in ("site", "menu")]
    scripts = [request("GET", f"/test-token/assets/{name}.js") for name in SCRIPTS]

    for css in styles:
        assert css["statusCode"] == 200 and css["headers"]["content-type"].startswith("text/css")
    for script in scripts:
        assert script["statusCode"] == 200
        assert script["headers"]["content-type"].startswith("text/javascript")
    assert request("GET", "/wrong-token/assets/room.js")["statusCode"] == 404
    assert request("GET", "/test-token/assets/handler.py")["statusCode"] == 404


def test_every_page_has_the_menu() -> None:
    for folder in FOLDERS:
        page = request("GET", f"/test-token/{folder}")["body"]
        loaded = [page.index(f'assets/{name}"') for name in ("avatar.js", "accounts.js", "menu.js")]
        assert loaded == sorted(loaded) and 'assets/menu.css"' in page, folder


def test_every_page_links_only_to_files_that_exist() -> None:
    import re

    for folder in FOLDERS:
        page = request("GET", f"/test-token/{folder}")["body"]
        for link in re.findall(r'(?:href|src)="([^"#:?]+)[^"#:]*"', page):
            parts = [part for part in f"test-token/{folder}{link}".split("/") if part != "."]
            while ".." in parts:
                index = parts.index("..")
                del parts[index - 1 : index + 1]
            target = "/" + "/".join(parts)
            assert request("GET", target)["statusCode"] == 200, f"{folder or 'home'} -> {link}"


@pytest.mark.parametrize(
    ("hand", "top", "action", "use"),
    [
        (["9S", "KS", "4D"], "6S", "take", "FLUSH_MADE"),
        (["5S", "8S", "JH"], "3S", "deck", "FLUSH_MADE"),
        (["5S", "5D", "KC"], "5H", "take", "PRILE"),
        (["AS", "7D", "4C"], "AH", "take", "PAIR"),
        (["9S", "10D", "KC"], "2H", "deck", "THROWN_BACK"),
        (["9S", "10D", "KC"], None, "deck", None),
    ],
)
def test_draw_advice(hand: list[str], top: str | None, action: str, use: str | None) -> None:
    status, body = advise({"phase": "draw", "hand": hand, "top": top})

    assert status == 200
    assert (body["action"], body["use"]) == (action, use)


def test_discard_advice() -> None:
    status, body = advise({"phase": "discard", "hand": ["4D", "4H", "4S", "7C"]})

    assert status == 200
    assert body["discard"] == "7C"
    assert body["value"] == 33


def test_draw_advice_on_the_last_turn_weighs_a_certain_gain_against_a_blind_card() -> None:
    # A blind card adds 2.8 on average to this hand. The usual rule wants 7 from a suited card.
    hand: list[str] = ["KS", "5D", "3C"]

    _, usual = advise({"phase": "draw", "hand": hand, "top": "6S"})
    _, last = advise({"phase": "draw", "hand": hand, "top": "6S", "bus_stopped": True})
    _, small = advise({"phase": "draw", "hand": hand, "top": "6D", "bus_stopped": True})

    assert (usual["action"], usual["use"], usual["gain"]) == ("deck", "SUITED", 6)
    assert (last["action"], last["use"], last["gain"], last["blind"]) == (
        "take",
        "LAST_TURN",
        6,
        2.8,
    )
    assert (small["action"], small["use"], small["gain"]) == ("deck", "LAST_TURN", 1)


def test_discard_advice_on_the_last_turn_keeps_the_highest_hand() -> None:
    hand: list[str] = ["JS", "4S", "6S", "6D"]

    _, usual = advise({"phase": "discard", "hand": hand})
    _, last = advise({"phase": "discard", "hand": hand, "bus_stopped": True})

    assert (usual["discard"], usual["value"]) == ("4S", 16)
    assert (last["discard"], last["value"]) == ("6D", 20)


@pytest.mark.parametrize(
    ("hand", "bus_stopped", "can_stop", "stop"),
    [
        (["6D", "7D", "KD"], False, True, True),
        (["5S", "7S", "9S"], False, True, True),
        (["2D", "2C", "2H"], False, True, True),
        (["6D", "7D", "KD"], True, False, False),
        (["6D", "7D", "KC"], False, False, False),
    ],
)
def test_stop_advice(hand: list[str], bus_stopped: bool, can_stop: bool, stop: bool) -> None:
    status, body = advise({"phase": "stop", "hand": hand, "bus_stopped": bus_stopped})

    assert status == 200
    assert (body["can_stop"], body["stop"]) == (can_stop, stop)


@pytest.mark.parametrize(
    "body",
    [
        {"phase": "draw", "hand": ["9S", "KS"], "top": "6S"},
        {"phase": "draw", "hand": ["9S", "KS", "4D"], "top": "9S"},
        {"phase": "draw", "hand": ["9S", "9S", "4D"], "top": "6S"},
        {"phase": "discard", "hand": ["9S", "KS", "4D"]},
        {"phase": "discard", "hand": ["9S", "KS", "4D", "1X"]},
        {"phase": "shuffle", "hand": ["9S", "KS", "4D"]},
        {"phase": "stop", "hand": "9S"},
        ["9S"],
    ],
)
def test_bad_requests_are_rejected(body: object) -> None:
    status, response = advise(body)

    assert status == 400
    assert "error" in response


def test_malformed_json_is_rejected() -> None:
    event = {
        "requestContext": {"http": {"method": "POST"}},
        "rawPath": "/test-token/api/advise",
        "body": "{not json",
    }

    assert tracker.handler(event)["statusCode"] == 400
