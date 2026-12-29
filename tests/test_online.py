import json
import os
import random
import sys
from pathlib import Path
from typing import Any

import pytest

os.environ["TRACKER_TOKEN"] = "test-token"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tracker"))

import handler as tracker  # noqa: E402
import online  # noqa: E402
import rooms  # noqa: E402
from store import DynamoStore, SqliteStore  # noqa: E402


def call(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    event = {
        "requestContext": {"http": {"method": "POST"}},
        "rawPath": "/test-token/api/game",
        "body": json.dumps(body),
    }
    response = tracker.handler(event)
    return response["statusCode"], json.loads(response["body"])


def ok(body: dict[str, Any]) -> dict[str, Any]:
    status, response = call(body)
    assert status == 200, response
    return response


def state(game: str, key: str) -> dict[str, Any]:
    return ok({"op": "state", "game": game, "key": key})["view"]


def table(people: int, bots: int, lives: int = 5) -> tuple[str, list[str]]:
    """Create a game, have the other people join, and deal. Returns the game and everyone's key."""
    created = ok({"op": "create", "name": "Ann", "lives": lives, "bots": bots})
    game: str = created["game"]
    keys: list[str] = [created["key"]]
    code: str = created["view"]["join"]
    for index in range(1, people):
        keys.append(ok({"op": "join", "game": game, "code": code, "name": f"P{index + 1}"})["key"])
    ok({"op": "start", "game": game, "key": keys[0]})
    return game, keys


def all_cards(doc: dict[str, Any]) -> list[str]:
    saved = doc["round"]
    return (
        saved["deck"] + saved["discard_pile"] + [card for hand in saved["hands"] for card in hand]
    )


def seat_keys(game: str, keys: list[str]) -> dict[int, str]:
    return {state(game, key)["you"]: key for key in keys}


@pytest.fixture(autouse=True)
def fresh_store(monkeypatch: pytest.MonkeyPatch) -> SqliteStore:
    store = SqliteStore()
    monkeypatch.setattr(tracker, "STORE", store)
    monkeypatch.setattr(rooms, "AGENT_TURN_SECONDS", 0)  # See test_agent_turns.py for the wait
    return store


def test_page_is_served() -> None:
    event = {"requestContext": {"http": {"method": "GET"}}, "rawPath": "/test-token/play/"}
    assert tracker.handler(event)["statusCode"] == 200
    event["rawPath"] = "/test-token/play"
    assert tracker.handler(event)["body"] == tracker.ADD_SLASH
    event["rawPath"] = "/nope/play/"
    assert tracker.handler(event)["statusCode"] == 404


def test_waiting_room() -> None:
    created = ok({"op": "create", "name": "Ann", "lives": 3, "bots": 1})
    game, host_key, code = created["game"], created["key"], created["view"]["join"]

    assert created["view"]["phase"] == "lobby" and created["view"]["host"] is True
    assert created["view"]["people"] == ["Ann"] and created["view"]["bots"] == 1

    bob = ok({"op": "join", "game": game, "code": code, "name": "Bob"})
    assert bob["view"]["people"] == ["Ann", "Bob"] and bob["view"]["host"] is False
    assert bob["view"]["you"] == 1 and bob["key"] != host_key

    # Two people who pick the same name are told apart
    ok({"op": "join", "game": game, "code": code, "name": "Bob"})
    assert state(game, host_key)["people"] == ["Ann", "Bob", "Bob 2"]

    # Only the host sets the agents or deals
    assert call({"op": "bots", "game": game, "key": bob["key"], "bots": 3})[0] == 400
    assert call({"op": "start", "game": game, "key": bob["key"]})[0] == 400
    assert ok({"op": "bots", "game": game, "key": host_key, "bots": 4})["view"]["bots"] == 4
    assert call({"op": "bots", "game": game, "key": host_key, "bots": 6})[0] == 400
    assert call({"op": "bots", "game": game, "key": host_key, "bots": -1})[0] == 400

    assert call({"op": "join", "game": game, "code": "wrong", "name": "Eve"})[0] == 400
    assert call({"op": "join", "game": "missing", "code": code, "name": "Eve"})[0] == 400

    view = ok({"op": "start", "game": game, "key": host_key})["view"]
    assert view["phase"] in ("draw", "discard") and len(view["seats"]) == 7
    status, body = call({"op": "join", "game": game, "code": code, "name": "Late"})
    assert status == 400 and "already started" in body["error"]

    # Dealing twice deals once
    again = ok({"op": "start", "game": game, "key": host_key})["view"]
    assert again["version"] == view["version"] and again["round_number"] == 1


def test_a_game_needs_two_players_and_fits_eight() -> None:
    alone = ok({"op": "create", "name": "Ann", "lives": 3, "bots": 0})
    status, body = call({"op": "start", "game": alone["game"], "key": alone["key"]})
    assert status == 400 and "at least 2" in body["error"]

    assert call({"op": "create", "name": "Ann", "lives": 3, "bots": 8})[0] == 400
    assert call({"op": "create", "name": "Ann", "lives": 0, "bots": 1})[0] == 400

    full = ok({"op": "create", "name": "Ann", "lives": 3, "bots": 6})
    code = full["view"]["join"]
    ok({"op": "join", "game": full["game"], "code": code, "name": "Bob"})
    status, body = call({"op": "join", "game": full["game"], "code": code, "name": "Cat"})
    assert status == 400 and "full" in body["error"]


@pytest.mark.parametrize(
    ("people", "bots", "kinds"),
    [
        (2, 2, ["human", "bot", "human", "bot"]),
        (1, 1, ["human", "bot"]),
        (1, 3, ["human", "bot", "bot", "bot"]),
        (3, 0, ["human", "human", "human"]),
        (2, 1, ["human", "human", "bot"]),
        (4, 4, ["human", "bot", "human", "bot", "human", "bot", "human", "bot"]),
    ],
)
def test_agents_are_spread_between_people(people: int, bots: int, kinds: list[str]) -> None:
    game, keys = table(people, bots)
    view = state(game, keys[0])

    assert [seat["kind"] for seat in view["seats"]] == kinds
    assert view["you"] == 0, "the host takes the first seat"
    assert sorted(seat_keys(game, keys)) == [i for i, kind in enumerate(kinds) if kind == "human"]
    assert view["seats"][view["current"]]["kind"] == "human", "the agents play up to a person"


def test_a_person_only_sees_their_own_hand(fresh_store: SqliteStore) -> None:
    game, keys = table(3, 2)
    doc = fresh_store.get(game)
    players = doc["round"]["players"]

    for seat, key in seat_keys(game, keys).items():
        view = state(game, key)
        assert view["hand"] == doc["round"]["hands"][players.index(seat)]

        text = json.dumps({k: v for k, v in view.items() if k not in ("hand", "drawn", "top")})
        hidden = set(all_cards(doc)) - set(view["hand"]) - set(doc["round"]["discard_pile"])
        shown = {card for other in view["seats"] for card in other["holds"]}
        assert not any(f'"{card}"' in text for card in hidden - shown)
        assert not any(person["key"] in json.dumps(view) for person in doc["people"])
        assert "record" not in view and "join" not in view


def test_requests_are_checked() -> None:
    game, keys = table(2, 2)
    seats = seat_keys(game, keys)
    view = state(game, keys[0])
    acting = seats[view["current"]]
    waiting = next(key for key in keys if key != acting)
    draw = {"type": "draw", "source": "deck"}

    assert call({"op": "state", "game": game, "key": "wrong"})[0] == 400
    assert call({"op": "state", "game": "missing", "key": keys[0]})[0] == 400
    assert call({"op": "dance", "game": game, "key": keys[0]})[0] == 400

    status, body = call(
        {"op": "act", "game": game, "key": waiting, "version": view["version"], "action": draw}
    )
    assert status == 400 and "not your turn" in body["error"]

    wrong = "discard" if view["phase"] == "draw" else "draw"
    request = {"op": "act", "game": game, "key": acting, "version": view["version"]}
    assert call(request | {"action": {"type": wrong}})[0] == 400
    if view["phase"] == "discard":
        assert call(request | {"action": {"type": "discard", "card": "not-a-card"}})[0] == 400

    # A move made from an out-of-date screen is not applied
    stale = ok(request | {"version": view["version"] - 1, "action": draw})
    assert stale["conflict"] is True and stale["view"]["version"] == view["version"]


def test_unchanged_state_is_cheap() -> None:
    game, keys = table(2, 2)
    version = state(game, keys[0])["version"]

    request = {"op": "state", "game": game, "key": keys[0], "version": version}
    assert call(request)[1] == {"unchanged": True}


def play_out(
    game: str, keys: list[str], store: SqliteStore, rng: random.Random, max_steps: int = 20000
) -> dict[str, Any]:
    """Play random legal moves for every person until the game ends, checking it as it goes."""
    seats = seat_keys(game, keys)
    for _ in range(max_steps):
        view = state(game, keys[0])
        doc = store.get(game)
        if doc["round"] is not None:
            cards = all_cards(doc)
            assert len(cards) == 52 and len(set(cards)) == 52

        if view["phase"] == "game_over":
            return view
        if view["phase"] == "round_over":
            for key in rng.sample(keys, len(keys)):
                ok({"op": "next", "game": game, "key": key, "round_number": view["round_number"]})
            assert state(game, keys[0])["round_number"] == view["round_number"] + 1
            continue

        seat = view["current"]
        assert view["seats"][seat]["kind"] == "human"
        mine = state(game, seats[seat])
        if mine["phase"] == "draw":
            assert len(mine["hand"]) == 3
            source = rng.choice(["deck", "discard"]) if mine["top"] else "deck"
            action: dict[str, Any] = {"type": "draw", "source": source}
        elif mine["phase"] == "discard":
            assert len(mine["hand"]) == 4
            action = {"type": "discard", "card": rng.choice(mine["hand"])}
        else:
            assert len(mine["hand"]) == 3
            action = {"type": "stop", "stop": rng.random() < 0.5}
        body = ok(
            {
                "op": "act",
                "game": game,
                "key": seats[seat],
                "version": mine["version"],
                "action": action,
            }
        )
        assert body["view"]["version"] == mine["version"] + 1
    raise AssertionError("The game did not finish")


@pytest.mark.parametrize(
    ("people", "bots", "seed"),
    [(2, 2, 0), (2, 2, 1), (1, 1, 2), (1, 5, 3), (3, 0, 4), (2, 0, 5), (5, 3, 6), (8, 0, 7)],
)
def test_full_games_play_to_the_end(
    people: int, bots: int, seed: int, fresh_store: SqliteStore
) -> None:
    random.seed(seed)
    rng = random.Random(seed)
    game, keys = table(people, bots, lives=2)

    final = play_out(game, keys, fresh_store, rng)

    lives = [seat["lives"] for seat in final["seats"]]
    alive = [seat for seat, n in enumerate(lives) if n > 0]
    assert len(lives) == people + bots
    assert final["showdown"] is not None
    assert len(alive) <= 1 or all(final["seats"][seat]["kind"] == "bot" for seat in alive)
    assert final["winner"] == (alive[0] if len(alive) == 1 else None)

    doc = fresh_store.get(game)
    record = fresh_store.decisions(game)
    assert record, "people's decisions are recorded beside the agent's"
    assert len(record) == doc["decisions"] and doc["record"] == []
    assert {entry["phase"] for entry in record} <= {"draw", "discard", "stop"}
    assert all({"hand", "choice", "agent", "lives"} <= set(entry) for entry in record)
    assert len(json.dumps(doc)) < 8000, "the game document stays small"

    # A rematch resets lives and deals again, once
    for key in keys:
        ok({"op": "again", "game": game, "key": key, "games_played": final["games_played"]})
    again = state(game, keys[0])
    assert [seat["lives"] for seat in again["seats"]] == [2] * (people + bots)
    assert again["round_number"] == 1 and again["phase"] in ("draw", "discard")


def test_showdown_reveals_hands_and_lives(fresh_store: SqliteStore) -> None:
    random.seed(3)
    rng = random.Random(3)
    game, keys = table(2, 2)
    seats = seat_keys(game, keys)

    for _ in range(500):
        view = state(game, keys[0])
        if view["phase"] == "round_over":
            break
        seat = view["current"]
        mine = state(game, seats[seat])
        if mine["phase"] == "draw":
            action: dict[str, Any] = {"type": "draw", "source": "deck"}
        elif mine["phase"] == "discard":
            action = {"type": "discard", "card": rng.choice(mine["hand"])}
        else:
            action = {"type": "stop", "stop": True}
        ok(
            {
                "op": "act",
                "game": game,
                "key": seats[seat],
                "version": mine["version"],
                "action": action,
            }
        )

    showdown = view["showdown"]
    assert set(showdown["hands"]) == {"0", "1", "2", "3"}
    assert all(len(hand) == 3 for hand in showdown["hands"].values())
    assert sum(showdown["lives_before"]) > sum(showdown["lives_after"])
    assert [seat["lives"] for seat in view["seats"]] == showdown["lives_after"]


def test_two_people_joining_at_once_both_get_in(
    fresh_store: SqliteStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = ok({"op": "create", "name": "Ann", "lives": 3, "bots": 0})
    game, code = created["game"], created["view"]["join"]
    real_update = fresh_store.update
    raced: list[bool] = []

    def update_after_someone_else(
        doc: dict[str, Any], expected: int, entries: list[dict[str, Any]]
    ) -> bool:
        if not raced:
            # Someone else's join lands between this request's read and its save
            raced.append(True)
            monkeypatch.setattr(fresh_store, "update", real_update)
            ok({"op": "join", "game": game, "code": code, "name": "Cat"})
        return real_update(doc, expected)

    monkeypatch.setattr(fresh_store, "update", update_after_someone_else)
    bob = ok({"op": "join", "game": game, "code": code, "name": "Bob"})

    assert bob["view"]["people"] == ["Ann", "Cat", "Bob"]
    assert bob["view"]["you"] == 2 and state(game, bob["key"])["you"] == 2


def test_games_saved_by_the_first_version_carry_on(fresh_store: SqliteStore) -> None:
    game, keys = table(2, 2)
    seats = seat_keys(game, keys)
    for _ in range(3):  # play a little, so there are moves to carry over
        view = state(game, keys[0])
        mine = state(game, seats[view["current"]])
        action: dict[str, Any] = (
            {"type": "draw", "source": "deck"}
            if mine["phase"] == "draw"
            else {"type": "discard", "card": mine["hand"][0]}
            if mine["phase"] == "discard"
            else {"type": "stop", "stop": False}
        )
        request = {"op": "act", "game": game, "key": seats[view["current"]]}
        ok(request | {"version": mine["version"], "action": action})
    expected = {key: state(game, key) for key in keys}

    # Rewrite the saved game the way the first version stored it
    doc = fresh_store.get(game)
    old_log: list[dict[str, Any]] = []
    for seat, move in sorted(doc["moves"].items()):
        if move["source"] is not None:
            draw = {"p": int(seat), "a": "draw", "src": move["source"]}
            old_log.append(draw | ({"card": move["took"]} if move["took"] else {}))
        if move["threw"] is not None:
            old_log.append({"p": int(seat), "a": "discard", "card": move["threw"]})
    if doc["stopper"] is not None:
        old_log.append({"p": doc["stopper"], "a": "stop"})
    by_seat = {person["seat"]: person for person in doc["people"]}
    doc["seats"] = [
        info | {"joined": True} | ({"key": by_seat[seat]["key"]} if seat in by_seat else {})
        for seat, info in enumerate(doc["seats"])
    ]
    doc["log"] = old_log
    for field in ("people", "bots", "join", "moves", "stopper"):
        del doc[field]
    assert fresh_store.update(doc, doc["version"])

    assert {key: state(game, key) for key in keys} == expected
    # ...and the upgraded game can be played on and saved
    view = state(game, keys[0])
    mine = state(game, seats[view["current"]])
    if mine["phase"] == "draw":
        request = {"op": "act", "game": game, "key": seats[view["current"]]}
        ok(request | {"version": mine["version"], "action": {"type": "draw", "source": "deck"}})
        assert "people" in fresh_store.get(game) and "log" not in fresh_store.get(game)


def test_a_game_saved_before_the_site_had_other_games_plays_on(fresh_store: SqliteStore) -> None:
    """The fixture is a game in mid-round, saved by the version that only knew Stop the Bus,
    with what each player was shown at the time."""
    fixture = json.loads(
        (Path(__file__).parent / "fixtures" / "stopbus_saved_game.json").read_text()
    )
    saved, keys = fixture["game"], fixture["keys"]
    assert "kind" not in saved
    fresh_store.create(saved)

    for key in keys:
        view = state(saved["id"], key)
        assert view.pop("kind") == "stopbus"
        assert view == fixture["views"][key]
    assert fresh_store.get(saved["id"]) == saved, "looking does not change it"

    seats = seat_keys(saved["id"], keys)
    view = state(saved["id"], keys[0])
    mine = state(saved["id"], seats[view["current"]])
    action: dict[str, Any] = (
        {"type": "draw", "source": "deck"}
        if mine["phase"] == "draw"
        else {"type": "discard", "card": mine["hand"][0]}
        if mine["phase"] == "discard"
        else {"type": "stop", "stop": False}
    )
    request = {"op": "act", "game": saved["id"], "key": seats[view["current"]]}
    after = ok(request | {"version": mine["version"], "action": action})["view"]
    assert after["version"] == mine["version"] + 1 and after["round_number"] >= view["round_number"]


class FakeDynamo:
    """Just enough of the DynamoDB client to exercise DynamoStore's requests."""

    class exceptions:  # noqa: N801
        class ConditionalCheckFailedException(Exception):
            pass

    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}

    def get_item(self, TableName: str, Key: dict[str, Any], ConsistentRead: bool) -> dict[str, Any]:  # noqa: N803
        item = self.items.get(Key["id"]["S"])
        return {"Item": item} if item else {}

    def put_item(  # noqa: N803
        self,
        TableName: str,  # noqa: N803
        Item: dict[str, Any],  # noqa: N803
        ConditionExpression: str | None = None,  # noqa: N803
        ExpressionAttributeNames: dict[str, str] | None = None,  # noqa: N803
        ExpressionAttributeValues: dict[str, Any] | None = None,  # noqa: N803
    ) -> None:
        existing = self.items.get(Item["id"]["S"])
        if ConditionExpression is None:
            allowed = True
        elif ConditionExpression == "attribute_not_exists(#id)":
            allowed = existing is None
        else:
            assert ConditionExpression == "#version = :expected"
            assert ExpressionAttributeNames == {"#version": "version"}
            expected = (ExpressionAttributeValues or {})[":expected"]
            allowed = existing is not None and existing["version"] == expected
        if not allowed:
            raise self.exceptions.ConditionalCheckFailedException()
        self.items[Item["id"]["S"]] = Item


def test_dynamo_store_round_trips_and_guards_versions() -> None:
    store = DynamoStore("games", client=FakeDynamo())
    doc = online.new_game({"name": "Ann", "lives": 3, "bots": 2})

    assert store.get(doc["id"]) is None
    store.create(doc)
    assert store.get(doc["id"]) == doc

    doc["version"] = 1
    assert store.update(doc, 0) is True
    assert store.update(doc, 0) is False
    assert store.get(doc["id"])["version"] == 1
    with pytest.raises(FakeDynamo.exceptions.ConditionalCheckFailedException):
        store.create(doc)

    store.log(doc["id"], 7, {"choice": "deck"}, doc["expires"])
    filed = store.client.items[f"{doc['id']}#decision-0007"]
    assert json.loads(filed["doc"]["S"]) == {"choice": "deck"}
