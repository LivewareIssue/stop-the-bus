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
from store import DynamoStore, MemoryStore  # noqa: E402


def call(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    event = {
        "requestContext": {"http": {"method": "POST"}},
        "rawPath": "/test-token/api/game",
        "body": json.dumps(body),
    }
    response = tracker.handler(event)
    return response["statusCode"], json.loads(response["body"])


def create(lives: int = 5) -> tuple[str, str, str]:
    status, body = call({"op": "create", "name": "Ann", "lives": lives})
    assert status == 200
    guest_key: str = body["view"]["guest_key"]
    return body["game"], body["key"], guest_key


def state(game: str, key: str) -> dict[str, Any]:
    status, body = call({"op": "state", "game": game, "key": key})
    assert status == 200, body
    return body["view"]


def all_cards(doc: dict[str, Any]) -> list[str]:
    saved = doc["round"]
    return (
        saved["deck"] + saved["discard_pile"] + [card for hand in saved["hands"] for card in hand]
    )


@pytest.fixture(autouse=True)
def fresh_store(monkeypatch: pytest.MonkeyPatch) -> MemoryStore:
    store = MemoryStore()
    monkeypatch.setattr(tracker, "STORE", store)
    return store


def test_page_is_served() -> None:
    event = {"requestContext": {"http": {"method": "GET"}}, "rawPath": "/test-token/play/"}
    assert tracker.handler(event)["statusCode"] == 200
    event["rawPath"] = "/test-token/play"
    assert tracker.handler(event)["statusCode"] == 308
    event["rawPath"] = "/nope/play/"
    assert tracker.handler(event)["statusCode"] == 404


def test_new_game_seats_two_people_and_two_agents(fresh_store: MemoryStore) -> None:
    game, host_key, guest_key = create()
    view = state(game, host_key)

    assert [seat["kind"] for seat in view["seats"]] == ["human", "bot", "human", "bot"]
    assert [seat["lives"] for seat in view["seats"]] == [5, 5, 5, 5]
    assert view["you"] == 0 and state(game, guest_key)["you"] == 2
    assert host_key != guest_key
    assert "guest_key" not in state(game, guest_key)

    # The agents have played up to the first person, who must now act
    assert view["seats"][view["current"]]["kind"] == "human"
    cards = all_cards(fresh_store.get(game))
    assert len(cards) == 52 and len(set(cards)) == 52


def test_a_person_only_sees_their_own_hand(fresh_store: MemoryStore) -> None:
    game, host_key, guest_key = create()
    doc = fresh_store.get(game)
    host_view, guest_view = state(game, host_key), state(game, guest_key)

    players = doc["round"]["players"]
    assert host_view["hand"] == doc["round"]["hands"][players.index(0)]
    assert guest_view["hand"] == doc["round"]["hands"][players.index(2)]

    for view in (host_view, guest_view):
        text = json.dumps({k: v for k, v in view.items() if k not in ("hand", "drawn", "top")})
        hidden = set(all_cards(doc)) - set(view["hand"]) - set(doc["round"]["discard_pile"])
        shown = {c for seat in view["seats"] for c in seat["holds"]}
        assert not any(f'"{card}"' in text for card in hidden - shown)
        assert "record" not in view and "key" not in json.dumps(view["seats"])


def test_requests_are_checked() -> None:
    game, host_key, guest_key = create()
    view = state(game, host_key)
    waiting_key = guest_key if view["current"] == 0 else host_key

    assert call({"op": "state", "game": game, "key": "wrong"})[0] == 400
    assert call({"op": "state", "game": "missing", "key": host_key})[0] == 400
    assert call({"op": "create", "lives": 0})[0] == 400
    assert call({"op": "dance", "game": game, "key": host_key})[0] == 400

    status, body = call(
        {
            "op": "act",
            "game": game,
            "key": waiting_key,
            "action": {"type": "draw", "source": "deck"},
        }
    )
    assert status == 400 and "not your turn" in body["error"]

    acting_key = host_key if view["current"] == 0 else guest_key
    wrong = "discard" if view["phase"] == "draw" else "draw"
    assert call({"op": "act", "game": game, "key": acting_key, "action": {"type": wrong}})[0] == 400
    if view["phase"] == "discard":
        action = {"type": "discard", "card": "not-a-card"}
        assert call({"op": "act", "game": game, "key": acting_key, "action": action})[0] == 400


def test_unchanged_state_is_cheap() -> None:
    game, host_key, _ = create()
    view = state(game, host_key)

    assert call({"op": "state", "game": game, "key": host_key, "version": view["version"]})[1] == {
        "unchanged": True
    }


def test_joining_sets_a_name() -> None:
    game, host_key, guest_key = create()
    assert state(game, host_key)["seats"][2]["joined"] is False

    call(
        {
            "op": "join",
            "game": game,
            "key": guest_key,
            "name": "  Bob   the   Builder with a long name ",
        }
    )

    seat = state(game, host_key)["seats"][2]
    assert seat["joined"] is True and seat["name"] == "Bob the Builde"


def play_out(
    game: str, keys: dict[int, str], store: MemoryStore, rng: random.Random, max_steps: int = 5000
) -> dict[str, Any]:
    """Play random legal moves for both people until the game ends, checking the game as it goes."""
    for _ in range(max_steps):
        view = state(game, keys[0])
        doc = store.get(game)
        if doc["round"] is not None:
            cards = all_cards(doc)
            assert len(cards) == 52 and len(set(cards)) == 52

        if view["phase"] == "game_over":
            return view
        if view["phase"] == "round_over":
            asker = rng.choice([0, 2])
            call(
                {
                    "op": "next",
                    "game": game,
                    "key": keys[asker],
                    "round_number": view["round_number"],
                }
            )
            call(
                {
                    "op": "next",
                    "game": game,
                    "key": keys[2 - asker],
                    "round_number": view["round_number"],
                }
            )
            assert state(game, keys[0])["round_number"] == view["round_number"] + 1
            continue

        seat = view["current"]
        assert view["seats"][seat]["kind"] == "human"
        mine = state(game, keys[seat])
        if mine["phase"] == "draw":
            assert len(mine["hand"]) == 3
            source = rng.choice(["deck", "discard"]) if mine["top"] else "deck"
            action: dict[str, Any] = {"type": "draw", "source": source}
        elif mine["phase"] == "discard":
            assert len(mine["hand"]) == 4
            action = {"type": "discard", "card": rng.choice(mine["hand"])}
        else:
            assert len(mine["hand"]) == 3 and mine["stopped_by"] is None
            action = {"type": "stop", "stop": rng.random() < 0.5}
        status, body = call({"op": "act", "game": game, "key": keys[seat], "action": action})
        assert status == 200, body
        assert body["view"]["version"] == mine["version"] + 1
    raise AssertionError("The game did not finish")


@pytest.mark.parametrize("seed", range(6))
def test_full_games_play_to_the_end(seed: int, fresh_store: MemoryStore) -> None:
    random.seed(seed)
    rng = random.Random(seed)
    game, host_key, guest_key = create(lives=2)
    keys = {0: host_key, 2: guest_key}

    final = play_out(game, keys, fresh_store, rng)

    lives = [seat["lives"] for seat in final["seats"]]
    alive = [seat for seat, n in enumerate(lives) if n > 0]
    assert final["showdown"] is not None
    assert len(alive) <= 1 or all(final["seats"][seat]["kind"] == "bot" for seat in alive)
    assert final["winner"] == (alive[0] if len(alive) == 1 else None)

    doc = fresh_store.get(game)
    record = fresh_store.records[game]
    assert record, "people's decisions are recorded beside the agent's"
    assert len(record) == doc["decisions"] and doc["record"] == []
    assert {entry["phase"] for entry in record} <= {"draw", "discard", "stop"}
    assert all({"hand", "choice", "agent", "lives"} <= set(entry) for entry in record)
    assert len(json.dumps(doc)) < 6000, "the game document stays small"

    # A rematch resets lives and deals again, once
    call({"op": "again", "game": game, "key": host_key, "games_played": final["games_played"]})
    call({"op": "again", "game": game, "key": guest_key, "games_played": final["games_played"]})
    again = state(game, host_key)
    assert [seat["lives"] for seat in again["seats"]] == [2, 2, 2, 2]
    assert again["round_number"] == 1 and again["phase"] in ("draw", "discard")


def test_showdown_reveals_hands_and_lives(fresh_store: MemoryStore) -> None:
    random.seed(3)
    rng = random.Random(3)
    game, host_key, guest_key = create(lives=5)
    keys = {0: host_key, 2: guest_key}

    for _ in range(500):
        view = state(game, host_key)
        if view["phase"] == "round_over":
            break
        seat = view["current"]
        mine = state(game, keys[seat])
        if mine["phase"] == "draw":
            action: dict[str, Any] = {"type": "draw", "source": "deck"}
        elif mine["phase"] == "discard":
            action = {"type": "discard", "card": rng.choice(mine["hand"])}
        else:
            action = {"type": "stop", "stop": True}
        call({"op": "act", "game": game, "key": keys[seat], "action": action})

    showdown = view["showdown"]
    assert set(showdown["hands"]) == {"0", "1", "2", "3"}
    assert all(len(hand) == 3 for hand in showdown["hands"].values())
    assert sum(showdown["lives_before"]) > sum(showdown["lives_after"])
    assert [seat["lives"] for seat in view["seats"]] == showdown["lives_after"]


def test_slower_of_two_simultaneous_requests_is_told_to_look_again(
    fresh_store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    game, host_key, guest_key = create()
    real_update = fresh_store.update
    monkeypatch.setattr(fresh_store, "update", lambda doc, expected: False)

    status, body = call({"op": "join", "game": game, "key": guest_key, "name": "Bob"})

    assert status == 200 and body["conflict"] is True
    assert body["view"]["seats"][2]["joined"] is False
    monkeypatch.setattr(fresh_store, "update", real_update)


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

    def put_item(
        self,
        TableName: str,
        Item: dict[str, Any],
        ConditionExpression: str | None = None,
        ExpressionAttributeNames: dict[str, str] | None = None,
        ExpressionAttributeValues: dict[str, Any] | None = None,
    ) -> None:  # noqa: N803
        existing = self.items.get(Item["id"]["S"])
        if ConditionExpression is None:
            ok = True
        elif ConditionExpression == "attribute_not_exists(#id)":
            ok = existing is None
        else:
            assert ConditionExpression == "#version = :expected" and ExpressionAttributeNames == {
                "#version": "version"
            }
            ok = (
                existing is not None
                and existing["version"] == (ExpressionAttributeValues or {})[":expected"]
            )
        if not ok:
            raise self.exceptions.ConditionalCheckFailedException()
        self.items[Item["id"]["S"]] = Item


def test_dynamo_store_round_trips_and_guards_versions() -> None:
    store = DynamoStore("games", client=FakeDynamo())
    doc = online.new_game("Ann", 3)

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
