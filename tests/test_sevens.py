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
import rooms  # noqa: E402
import sevens  # noqa: E402
from rooms import GameError  # noqa: E402
from store import SqliteStore  # noqa: E402

EMPTY: dict[str, Any] = {"S": None, "H": None, "D": None, "C": None}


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


def table(people: int, bots: int) -> tuple[str, list[str]]:
    created = ok({"op": "create", "kind": "sevens", "name": "Ann", "bots": bots})
    game: str = created["game"]
    keys: list[str] = [created["key"]]
    for index in range(1, people):
        request = {"op": "join", "game": game, "code": created["view"]["join"]}
        keys.append(ok(request | {"name": f"P{index + 1}"})["key"])
    ok({"op": "start", "game": game, "key": keys[0]})
    return game, keys


@pytest.fixture(autouse=True)
def fresh_store(monkeypatch: pytest.MonkeyPatch) -> SqliteStore:
    store = SqliteStore()
    monkeypatch.setattr(tracker, "STORE", store)
    monkeypatch.setattr(rooms, "AGENT_TURN_SECONDS", 0)  # See test_agent_turns.py for the wait
    return store


def position(hands: list[list[str]], board: dict[str, Any], pile: list[str]) -> dict[str, Any]:
    """A game of people only, put into an exact position with the first person to play."""
    doc = sevens.new_game({"name": "P0", "bots": 0})
    doc["people"] = [{"name": f"P{seat}", "key": f"k{seat}", "seat": seat} for seat in range(3)]
    doc["seats"] = [{"name": f"P{seat}", "kind": "human"} for seat in range(len(hands))]
    doc.update(
        phase="play",
        turn=0,
        hands=[list(hand) for hand in hands],
        board=EMPTY | board,
        pile=list(pile),
        moves=[None] * len(hands),
        drawn=[None] * len(hands),
        knocks=[0] * len(hands),
    )
    return doc


def test_waiting_room_and_limits() -> None:
    created = ok({"op": "create", "kind": "sevens", "name": "Ann", "bots": 0})
    assert created["view"]["kind"] == "sevens" and created["view"]["max_players"] == 8
    assert call({"op": "start", "game": created["game"], "key": created["key"]})[0] == 400
    assert call({"op": "create", "kind": "sevens", "name": "Ann", "bots": 8})[0] == 400


@pytest.mark.parametrize(
    ("players", "each", "extra"),
    # 52 divides exactly between 2 and 4 players, so they each give one card to the pile
    [(2, 25, 2), (3, 17, 1), (4, 12, 4), (5, 10, 2), (6, 8, 4), (7, 7, 3), (8, 6, 4)],
)
def test_the_deal(players: int, each: int, extra: int) -> None:
    random.seed(players)
    for _ in range(100):
        hands, pile = sevens.deal(players)
        assert [len(hand) for hand in hands] == [each] * players and len(pile) == extra
        assert len({card for hand in [*hands, pile] for card in hand}) == 52


def test_the_seven_of_diamonds_starts() -> None:
    doc = position([["7D", "7S", "8D"], ["6D"], ["AC"]], {}, ["KC"])
    assert sevens.open_places(doc["board"]) == ["7D"]
    assert sevens.legal_cards(doc, 0) == ["7D"], "even another 7 has to wait"

    sevens.act(doc, 0, {"type": "play", "card": "7D"})
    assert doc["board"] == EMPTY | {"D": [7, 7]}
    assert doc["turn"] == 1, "play goes clockwise"
    assert sorted(sevens.open_places(doc["board"])) == ["6D", "7C", "7H", "7S", "8D"]


def test_everyone_draws_until_the_seven_of_diamonds_is_found() -> None:
    # The next card to be drawn is the last in the pile
    doc = position([["7S"], ["KS"], ["KH"]], {}, ["AC", "7D", "2C"])
    doc.update(dealer=1, turn=2)
    sevens.act(doc, 2, {"type": "knock"})
    assert doc["hands"][2] == ["KH", "2C"] and doc["turn"] == 0
    assert sevens.view(doc, 1)["seeking"], "everyone knows it has not turned up"
    with pytest.raises(GameError, match="does not fit"):
        sevens.act(doc, 0, {"type": "play", "card": "7S"})

    sevens.act(doc, 0, {"type": "knock"})
    assert doc["turn"] == 0 and sevens.legal_cards(doc, 0) == ["7D"], "they play it at once"
    assert not sevens.view(doc, 1)["seeking"]
    with pytest.raises(GameError, match="can play"):
        sevens.act(doc, 0, {"type": "knock"})

    sevens.act(doc, 0, {"type": "play", "card": "7D"})
    assert doc["board"]["D"] == [7, 7] and doc["turn"] == 1 and doc["pile"] == ["AC"]


def test_the_search_starts_left_of_the_dealer() -> None:
    random.seed(1)
    found: list[int] = []
    for _ in range(1000):
        doc = sevens.new_game({"name": "P0", "bots": 0})
        doc["seats"] = [{"name": f"P{seat}", "kind": "human"} for seat in range(4)]
        sevens.begin_game(doc)
        if not sevens.seeking(doc):
            assert "7D" in doc["hands"][doc["turn"]]
            continue
        left = (doc["dealer"] + 1) % 4
        assert doc["turn"] == left
        while sevens.seeking(doc):
            assert sevens.legal_cards(doc, doc["turn"]) == []
            sevens.knock(doc, doc["turn"])
        assert "7D" in doc["hands"][doc["turn"]]
        found.append((doc["turn"] - left) % 4)
    assert 50 < len(found) < 110, "4 of the 52 cards are in the pile, so about 77 times"
    assert set(found) == {0, 1, 2, 3}


def test_only_the_ends_of_each_suit_are_open() -> None:
    board = {"D": [5, 10], "S": [1, 9], "C": [3, 13], "H": None}
    assert sorted(sevens.open_places(board)) == ["10S", "2C", "4D", "7H", "JD"]
    assert len(sevens.open_places({letter: [6, 8] for letter in "SHDC"})) == 8
    assert sevens.open_places({letter: [1, 13] for letter in "SHDC"}) == []


def test_you_have_to_play_if_you_can() -> None:
    doc = position([["4D", "2D"], ["KS"], ["KH"]], {"D": [5, 10]}, ["AC"])
    with pytest.raises(GameError, match="can play"):
        sevens.act(doc, 0, {"type": "knock"})
    with pytest.raises(GameError, match="does not fit"):
        sevens.act(doc, 0, {"type": "play", "card": "2D"})
    with pytest.raises(GameError, match="not in your hand"):
        sevens.act(doc, 0, {"type": "play", "card": "JD"})
    with pytest.raises(GameError, match="not your turn"):
        sevens.act(doc, 1, {"type": "knock"})
    assert doc["hands"][0] == ["4D", "2D"] and doc["turn"] == 0


def test_knocking_takes_an_extra_card_while_there_are_any() -> None:
    doc = position([["2D"], ["KS"], ["KH"]], {"D": [5, 10]}, ["4D"])
    sevens.act(doc, 0, {"type": "knock"})
    assert doc["hands"][0] == ["2D", "4D"] and doc["pile"] == []
    assert doc["turn"] == 1, "the turn is over, even though the new card fits"

    sevens.act(doc, 1, {"type": "knock"})
    assert doc["hands"][1] == ["KS"], "with no pile left, a knock is just a knock"
    assert doc["moves"][1] == {"type": "knock", "took": False} and doc["turn"] == 2

    # Everyone sees that a card was taken, and only the player who took it sees which
    assert sevens.view(doc, 0)["drawn"] == "4D"
    assert sevens.view(doc, 0)["seats"][0]["last"] == {"type": "knock", "took": True}
    assert '"4D"' not in json.dumps(sevens.view(doc, 1) | {"open": []})


def test_running_out_of_cards_wins() -> None:
    doc = position([["4D"], ["3D"], ["KH"]], {"D": [5, 10]}, ["AC"])
    sevens.act(doc, 0, {"type": "play", "card": "4D"})
    assert doc["phase"] == "game_over" and doc["winner"] == 0
    with pytest.raises(GameError):
        sevens.act(doc, 1, {"type": "play", "card": "3D"})


def test_hands_go_red_and_black_with_aces_low() -> None:
    hand = ["AS", "4D", "JC", "7H", "2S", "KH"]
    for _ in range(5):
        random.shuffle(hand)
        assert sevens.sort_hand(hand) == ["7H", "KH", "JC", "4D", "AS", "2S"]


def test_a_person_only_sees_their_own_hand(fresh_store: SqliteStore) -> None:
    game, keys = table(3, 2)
    doc = fresh_store.get(game)
    for key in keys:
        view = state(game, key)
        assert view["hand"] == doc["hands"][view["you"]]
        assert view["pile"] == len(doc["pile"]), "how many are left, not which"
        # Which places are open is public, so those may name a card that somebody holds
        text = json.dumps({k: v for k, v in view.items() if k not in ("hand", "legal", "open")})
        hidden = [c for s, hand in enumerate(doc["hands"]) if s != view["you"] for c in hand]
        assert not any(f'"{card}"' in text for card in hidden + doc["pile"])
        assert not any(person["key"] in json.dumps(view) for person in doc["people"])


def test_the_agent_opens_its_own_cards_and_blocks_the_others() -> None:
    # The 8 of spades leads to its king; the 6 of hearts would only help everyone else
    assert sevens.agent_play(["8S", "KS", "6H"], ["8S", "6H"]) == "8S"
    # A king makes room for nobody, so it goes before a card that does
    assert sevens.agent_play(["6H", "KC"], ["6H", "KC"]) == "KC"
    # The 4 of clubs leads down to the ace, not back up to the 10
    assert sevens.agent_play(["4C", "10C", "QD", "KD"], ["4C", "QD"]) == "QD"


@pytest.mark.parametrize(
    ("people", "bots", "seed"),
    [(1, 1, 0), (2, 0, 1), (1, 2, 2), (2, 2, 3), (1, 4, 4), (3, 3, 5), (5, 2, 6), (1, 7, 7)],
)
def test_full_games_play_to_the_end(
    people: int, bots: int, seed: int, fresh_store: SqliteStore
) -> None:
    random.seed(seed)
    rng = random.Random(seed)
    game, keys = table(people, bots)
    seats = {state(game, key)["you"]: key for key in keys}

    for _ in range(500):
        doc = fresh_store.get(game)
        played = [
            sevens.card_at(letter, place)
            for letter, ends in doc["board"].items()
            if ends
            for place in range(ends[0], ends[1] + 1)
        ]
        everywhere = [card for hand in doc["hands"] for card in hand] + doc["pile"] + played
        assert len(everywhere) == 52 == len(set(everywhere)), "every card is in one place"
        if doc["phase"] == "game_over":
            break

        key = seats[doc["turn"]]
        mine = state(game, key)
        assert mine["can_knock"] == (not mine["legal"])
        if mine["opening"]:
            assert mine["legal"] == ([] if mine["seeking"] else ["7D"])
        action = (
            {"type": "knock"}
            if mine["can_knock"]
            else {"type": "play", "card": rng.choice(mine["legal"])}
        )
        ok({"op": "act", "game": game, "key": key, "version": mine["version"], "action": action})
    else:
        raise AssertionError("The game did not finish")

    final = state(game, keys[0])
    assert [s["cards"] for s in final["seats"]].count(0) == 1
    assert final["seats"][final["winner"]]["cards"] == 0
    record = fresh_store.decisions(game)
    assert all(e["choice"] in e["legal"] and e["agent"] in e["legal"] for e in record)
    assert len(json.dumps(doc)) < 6000, "the game document stays small"

    for key in keys:
        ok({"op": "again", "game": game, "key": key, "games_played": final["games_played"]})
    again = fresh_store.get(game)
    assert again["phase"] == "play" and again["games_played"] == 1, "asking twice deals once"


def test_agents_alone_finish_a_game() -> None:
    random.seed(9)
    wins: set[int] = set()
    for _ in range(200):
        doc = sevens.new_game({"name": "Ann", "bots": 3})
        doc["seats"] = [{"name": f"Agent {seat}", "kind": "bot"} for seat in range(4)]
        sevens.begin_game(doc)
        assert doc["phase"] == "game_over"
        wins.add(doc["winner"])
    assert wins == {0, 1, 2, 3}, "every seat wins sometimes"
