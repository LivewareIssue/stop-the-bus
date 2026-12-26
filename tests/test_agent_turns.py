"""Agents take their turns one at a time, with a pause before each so people can follow."""

import json
import os
import random
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

os.environ["TRACKER_TOKEN"] = "test-token"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tracker"))

import handler as tracker  # noqa: E402
import rooms  # noqa: E402
import trumps  # noqa: E402
from store import SqliteStore  # noqa: E402

KINDS: tuple[str, ...] = ("stopbus", "trumps", "sevens", "blob", "whist")
WAIT: float = rooms.AGENT_TURN_SECONDS


class Clock:
    def __init__(self) -> None:
        self.now: float = 1_000_000.0

    def time(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(rooms, "time", SimpleNamespace(time=clock.time))
    monkeypatch.setattr(tracker, "STORE", SqliteStore())
    return clock


def ok(body: dict[str, Any]) -> dict[str, Any]:
    event = {
        "requestContext": {"http": {"method": "POST"}},
        "rawPath": "/test-token/api/game",
        "body": json.dumps(body),
    }
    response = tracker.handler(event)
    assert response["statusCode"] == 200, response["body"]
    return json.loads(response["body"])


def table(kind: str, people: int, bots: int) -> tuple[str, list[str], dict[str, Any]]:
    """A game that has started, with as many of these players as it has room for."""
    most: int = tracker.GAMES[kind].MAX_PLAYERS
    people = min(people, most)
    bots = min(bots, most - people)
    created = ok({"op": "create", "kind": kind, "name": "Ann", "bots": bots})
    game: str = created["game"]
    keys: list[str] = [created["key"]]
    for _ in range(1, people):
        request = {"op": "join", "game": game, "code": created["view"]["join"]}
        keys.append(ok(request)["key"])
    return game, keys, ok({"op": "start", "game": game, "key": keys[0]})


def look(game: str, key: str, version: int | None = None) -> dict[str, Any]:
    return ok({"op": "state", "game": game, "key": key, "version": version})


def whose_turn(view: dict[str, Any]) -> int | None:
    return view["current"] if view["kind"] == "stopbus" else view["turn"]


def agents_turn(view: dict[str, Any]) -> bool:
    seat = whose_turn(view)
    return seat is not None and view["seats"][seat]["kind"] == "bot"


def any_move(view: dict[str, Any], rng: random.Random) -> dict[str, Any]:
    """A random legal action for the person whose turn it is."""
    if view["kind"] == "stopbus":
        if view["phase"] == "draw":
            return {"type": "draw", "source": "deck"}
        if view["phase"] == "discard":
            return {"type": "discard", "card": rng.choice(view["hand"])}
        return {"type": "stop", "stop": True}
    if view["phase"] == "trumps":
        return {"type": "trumps", "suit": "S"}
    if view["phase"] == "bid":
        bids = [bid for bid in range(view["hand_size"] + 1) if bid != view["blocked_bid"]]
        return {"type": "bid", "bid": rng.choice(bids)}
    if view.get("hidden"):
        return {"type": "play"}
    if view.get("can_hold"):
        # The holder of a blind dog's chance cannot name the card
        play = {"type": "play", "card": None if view["blind"] else view["hand"][0]}
        return rng.choice([{"type": "hold"}, play])
    if view.get("can_knock"):
        return {"type": "knock"}
    return {"type": "play", "card": rng.choice(view["legal"])}


def test_the_wait_is_a_second_and_a_half() -> None:
    assert WAIT == 1.5


@pytest.mark.parametrize("kind", [kind for kind in KINDS if kind != "whist"])
def test_agents_play_one_turn_at_a_time(kind: str, clock: Clock) -> None:
    for seed in range(20):
        random.seed(seed)
        game, keys, answer = table(kind, 2, 3)
        if agents_turn(answer["view"]):
            break
    view = answer["view"]
    assert answer["agent_in"] == WAIT

    clock.now += WAIT - 0.1
    early = look(game, keys[0], view["version"])
    assert early == {"unchanged": True, "agent_in": 0.1}, "it is not time yet"

    clock.now += 0.1
    seat = whose_turn(view)
    played = look(game, keys[0], view["version"])
    assert played["view"]["version"] == view["version"] + 1
    assert whose_turn(played["view"]) != seat

    # The other person asks at the same moment: they see that turn, and it is not played twice
    other = look(game, keys[1], view["version"])
    assert other["view"]["version"] == played["view"]["version"]
    assert ("agent_in" in other) == agents_turn(other["view"])


@pytest.mark.parametrize("kind", KINDS)
def test_nobody_waits_on_a_clock_for_a_person(kind: str, clock: Clock) -> None:
    game, keys, answer = table(kind, 3, 0)
    assert "agent_in" not in answer
    clock.now += 60
    assert look(game, keys[0], answer["view"]["version"]) == {"unchanged": True}


@pytest.mark.parametrize("kind", KINDS)
def test_looking_at_the_waiting_room_plays_nothing(kind: str) -> None:
    created = ok({"op": "create", "kind": kind, "name": "Ann", "bots": 1})
    version = created["view"]["version"]
    assert look(created["game"], created["key"], version) == {"unchanged": True}


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("kind", KINDS)
def test_every_agent_turn_is_waited_for(kind: str, seed: int, clock: Clock) -> None:
    random.seed(seed)
    rng = random.Random(seed)
    game, keys, answer = table(kind, 1, 3)
    waits = 0

    for _ in range(5000):
        view = answer["view"]
        if view["phase"] == "game_over":
            break
        request = {"game": game, "key": keys[0], "version": view["version"]}
        if "agent_in" in answer:
            assert agents_turn(view) and answer["agent_in"] == WAIT
            waits += 1
            clock.now += WAIT
            answer = ok(request | {"op": "state"})
        elif view["phase"] in ("round_over", "hand_over", "scores"):
            number = {k: view[k] for k in ("round_number", "hand_number", "phase") if k in view}
            answer = ok(request | number | {"op": "next"})
        else:
            assert whose_turn(view) == view["you"]
            answer = ok(request | {"op": "act", "action": any_move(view, rng)})
    else:
        raise AssertionError("The game did not finish")

    assert waits > 3
    assert "agent_in" not in answer, "nothing is due once the game is over"


def test_agents_do_not_keep_people_waiting_once_they_are_all_out() -> None:
    random.seed(1)
    doc = trumps.new_game({"name": "Ann", "bots": 2})
    trumps.start(doc, rooms.HOST)
    # Ann has used her dog's chance and takes no trick in the hand that is ending
    doc.update(phase="play", hand_size=4, tricks_played=3, tricks_won=[0, 2, 1], trumps="S")
    doc.update(used_dog=[True] * 3, hands=[["2H"], ["AH"], ["3H"]], agent_due=None)
    trumps.begin_trick(doc, 1)
    while doc["phase"] == "play":
        if doc["turn"] == 0:
            trumps.act(doc, rooms.HOST, {"type": "play", "card": "2H"})
        else:
            doc["agent_due"] = 0  # Long overdue
            trumps.run(doc)
    assert doc["status"][0] == trumps.OUT and doc["phase"] == "game_over"
    assert doc["agent_due"] is None
