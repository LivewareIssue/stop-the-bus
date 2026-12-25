import json
import os
import random
import sys
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

os.environ["TRACKER_TOKEN"] = "test-token"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tracker"))

import handler as tracker  # noqa: E402
import rooms  # noqa: E402
import trumps  # noqa: E402
from store import SqliteStore  # noqa: E402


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
    created = ok({"op": "create", "kind": "trumps", "name": "Ann", "bots": bots})
    game: str = created["game"]
    keys: list[str] = [created["key"]]
    for index in range(1, people):
        request = {"op": "join", "game": game, "code": created["view"]["join"]}
        keys.append(ok(request | {"name": f"P{index + 1}"})["key"])
    ok({"op": "start", "game": game, "key": keys[0]})
    return game, keys


def seat_keys(game: str, keys: list[str]) -> dict[int, str]:
    return {state(game, key)["you"]: key for key in keys}


@pytest.fixture(autouse=True)
def fresh_store(monkeypatch: pytest.MonkeyPatch) -> SqliteStore:
    store = SqliteStore()
    monkeypatch.setattr(tracker, "STORE", store)
    monkeypatch.setattr(rooms, "AGENT_TURN_SECONDS", 0)  # See test_agent_turns.py for the wait
    return store


def started(players: int, hands: list[list[str]], **fields: Any) -> dict[str, Any]:
    """A game of agents only, put into an exact position for testing the rules."""
    doc = trumps.new_game({"name": "Ann", "bots": players - 1})
    doc["seats"] = [{"name": f"S{seat}", "kind": "bot"} for seat in range(players)]
    doc["people"][0]["seat"] = 0
    doc.update(
        phase="play",
        status=[trumps.IN] * players,
        used_dog=[False] * players,
        hands_in=[1] * players,
        hand_size=max(len(hand) for hand in hands),
        hand_number=1,
        dealer=players - 1,
        hands=[list(hand) for hand in hands],
        trumps="S",
        chooser=0,
        tricks_won=[0] * players,
        tricks_played=0,
    )
    doc.update(fields)
    if any(doc["hands"]):
        trumps.begin_trick(doc, doc["dealer"] + 1)
    return doc


def test_waiting_room_and_limits() -> None:
    created = ok({"op": "create", "kind": "trumps", "name": "Ann", "bots": 0})
    assert created["view"]["kind"] == "trumps" and created["view"]["max_players"] == 7
    assert call({"op": "start", "game": created["game"], "key": created["key"]})[0] == 400
    assert call({"op": "create", "kind": "trumps", "name": "Ann", "bots": 7})[0] == 400
    assert call({"op": "create", "kind": "snap", "name": "Ann"})[0] == 400


def test_first_hand_deals_seven_and_turns_up_trumps(fresh_store: SqliteStore) -> None:
    game, keys = table(3, 1)
    view = state(game, keys[0])
    doc = fresh_store.get(game)

    assert view["hand_size"] == 7 and view["hand_number"] == 1
    assert view["trumps"] == view["turn_up"][-1], "the turned-up card sets trumps"
    assert view["chooser"] is None
    dealt = [card for hand in doc["hands"] for card in hand] + [p["card"] for p in doc["trick"]]
    assert len(dealt) == 28 and len(set(dealt + [doc["turn_up"]])) == 29
    assert view["seats"][view["turn"]]["kind"] == "human", "the agents play up to a person"


def suits_of(hand: list[str]) -> str:
    """The suits in a hand from left to right, checking that each is all in one place."""
    order = "".join(dict.fromkeys(trumps.suit(card) for card in hand))
    assert [trumps.suit(card) for card in hand] == [s for s in order for c in hand if c[-1] == s]
    return order


def colours_take_turns(suits: str) -> bool:
    """Whether red and black alternate, as far as the suits allow."""
    if set(suits) in ({"H", "D"}, {"S", "C"}):
        return True
    return all((a in "HD") != (b in "HD") for a, b in pairwise(suits))


@pytest.mark.parametrize(
    ("hand", "suits"),
    [
        (["7H", "4D", "JC", "AS"], "SHCD"),
        (["7H", "QD", "JC", "AS", "2S"], "SDCH"),
        (["KD", "AH", "QC", "3S"], "HCDS"),
        # Three suits: the colour with two of them goes on the outside, even with lower cards
        (["AH", "3S", "9C"], "CHS"),
        (["AH", "3D", "KC", "2C"], "HCD"),
        (["5S", "9C"], "CS"),
        (["5D", "9C"], "CD"),
        ([], ""),
    ],
)
def test_hands_go_red_and_black_by_highest_card(hand: list[str], suits: str) -> None:
    for _ in range(5):
        random.shuffle(hand)
        assert suits_of(trumps.sort_hand(hand)) == suits


def test_suits_with_the_same_highest_card_go_either_way() -> None:
    found = set()
    for _ in range(200):
        hand = ["AS", "AC", "AH", "KD", "2D"]
        random.shuffle(hand)
        found.add(suits_of(trumps.sort_hand(hand)))
    assert found == {"SHCD", "CHSD", "HSDC", "HCDS"}


def test_cards_in_a_suit_run_down_from_the_highest() -> None:
    assert trumps.sort_hand(["2S", "10H", "AS", "JS", "KH"]) == ["AS", "JS", "2S", "KH", "10H"]


def test_a_hand_stays_put_as_it_is_played() -> None:
    hand = trumps.sort_hand(["AS", "3S", "KH", "QC", "2D"])
    assert trumps.without(hand, "AS") == ["3S", "KH", "QC", "2D"], "spades are no longer highest"
    # With no hearts left, the diamonds move between the two black suits
    assert trumps.without(hand, "KH") == ["AS", "3S", "2D", "QC"]
    for seed in range(300):
        rng = random.Random(seed)
        hand = trumps.sort_hand(rng.sample(trumps.full_pack(), 7))
        while hand:
            assert colours_take_turns(suits_of(hand)), hand
            card = rng.choice(hand)
            left = trumps.without(hand, card)
            assert sorted([*left, card]) == sorted(hand)
            hand = left


def test_a_person_only_sees_their_own_hand(fresh_store: SqliteStore) -> None:
    game, keys = table(3, 2)
    doc = fresh_store.get(game)

    for seat, key in seat_keys(game, keys).items():
        view = state(game, key)
        assert sorted(view["hand"]) == sorted(doc["hands"][seat])
        others = {card for other, hand in enumerate(doc["hands"]) if other != seat for card in hand}
        text = json.dumps({k: v for k, v in view.items() if k != "hand"})
        assert not any(f'"{card}"' in text for card in others)
        assert not any(person["key"] in json.dumps(view) for person in doc["people"])


def test_following_suit_is_enforced() -> None:
    doc = started(2, [["AH", "2S"], ["KH", "3C"]], dealer=1)
    assert doc["turn"] == 0
    trumps.play_card(doc, 0, "AH")

    assert trumps.legal_cards(doc, 1) == ["KH"], "holding a heart, you must play it"
    doc["hands"][1] = ["3C", "4D"]
    assert trumps.legal_cards(doc, 1) == ["3C", "4D"], "with none of the suit, anything goes"


@pytest.mark.parametrize(
    ("plays", "winner"),
    [
        (["9H", "KH", "2H"], 1),  # highest of the suit led
        (["9H", "KD", "2H"], 0),  # a card of another suit cannot win
        (["9H", "2S", "AH"], 1),  # any trump beats the suit led
        (["9H", "2S", "3S"], 2),  # the highest trump wins
        (["2S", "AH", "KS"], 2),  # trumps may be led
    ],
)
def test_who_wins_a_trick(plays: list[str], winner: int) -> None:
    trick = [{"seat": seat, "card": card} for seat, card in enumerate(plays)]
    assert trumps.winning_play(trick, "S")["seat"] == winner


def end_hand(
    size: int, status: list[str], tricks: list[int], used: list[bool] | None = None
) -> dict[str, Any]:
    doc = started(len(status), [[] for _ in status])
    doc.update(
        hand_size=size,
        status=list(status),
        tricks_won=list(tricks),
        used_dog=used or [s != trumps.IN for s in status],
    )
    trumps.finish_hand(doc)
    return doc


@pytest.mark.parametrize(
    ("size", "was", "tricks", "used", "becomes"),
    [
        (7, "in", 0, False, "dog"),  # dog's chance on the 6-card hand
        (6, "in", 0, False, "dog"),  # ...and on the 5-card hand
        (5, "in", 0, False, "out"),  # but not on the 4-card hand
        (3, "in", 0, False, "out"),
        (6, "dog", 0, True, "blind"),  # blind dog's chance on the 5-card hand
        (5, "dog", 0, True, "blind"),  # on the 4-card hand, having had the dog's chance on 5
        (5, "blind", 0, True, "out"),
        (4, "blind", 0, True, "out"),
        (6, "dog", 1, True, "in"),  # winning a trick puts you back in
        (4, "blind", 1, True, "in"),
        (6, "in", 0, True, "out"),  # each player gets one dog's chance
        (7, "in", 2, False, "in"),
    ],
)
def test_dogs_chances(size: int, was: str, tricks: int, used: bool, becomes: str) -> None:
    doc = end_hand(size, [was, "in", "in"], [tricks, 3, 2], [used, False, False])

    assert doc["status"][0] == becomes
    assert doc["summary"]["before"][0] == was and doc["summary"]["after"][0] == becomes


def test_everyone_who_goes_out_together_gets_a_dogs_chance() -> None:
    doc = end_hand(7, ["in", "in", "in", "in"], [0, 7, 0, 0])

    assert doc["status"] == ["dog", "in", "dog", "dog"]
    assert doc["phase"] == "hand_over" and doc["chooser"] == 1


def test_most_tricks_chooses_trumps_after_looking() -> None:
    doc = end_hand(7, ["in", "in", "in"], [2, 4, 1])
    assert doc["chooser"] == 1 and doc["summary"]["cut"] == []

    trumps.deal_next(doc)
    assert doc["phase"] == "trumps" and doc["turn"] == 1 and doc["trumps"] is None
    assert doc["hand_size"] == 6 and [len(hand) for hand in doc["hands"]] == [6, 6, 6]
    assert doc["turn_up"] is None


def test_a_tie_is_cut_and_the_lowest_card_chooses(monkeypatch: pytest.MonkeyPatch) -> None:
    packs = iter([["2H", "KS", "KD"], ["9C", "AS", "3D"]])  # popped from the end
    monkeypatch.setattr(trumps, "full_pack", lambda: list(next(packs)))
    monkeypatch.setattr(trumps.random, "shuffle", lambda pack: None)

    chooser, rounds = trumps.cut_for_trumps([0, 1, 2])

    # First cut: seats 0 and 1 both cut kings and seat 2 the two, so seat 2 chooses
    assert rounds == [{"0": "KD", "1": "KS", "2": "2H"}] and chooser == 2

    packs = iter([["AH", "5S", "5D"], ["9C", "AS", "3D"]])
    chooser, rounds = trumps.cut_for_trumps([0, 1, 2])
    # Seats 0 and 1 tie on fives and cut again; ace is high, so the three chooses
    assert rounds == [{"0": "5D", "1": "5S", "2": "AH"}, {"0": "3D", "1": "AS"}] and chooser == 0


def test_a_dogs_chance_is_one_card_played_when_you_like() -> None:
    doc = started(
        3,
        [["AH", "3D"], ["KC"], ["2H", "4D"]],
        status=["in", "dog", "in"],
        used_dog=[False, True, False],
        dealer=2,
        trumps="C",
    )
    assert doc["order"] == [0, 1, 2]
    trumps.play_card(doc, 0, "AH")
    trumps.hold_card(doc, 1)  # the dog keeps the card back
    trumps.play_card(doc, 2, "2H")
    assert doc["tricks_won"] == [1, 0, 0] and doc["last_trick"]["held"] == [1]

    assert doc["order"] == [0, 1, 2] and doc["hands"][1] == ["KC"]
    trumps.play_card(doc, 0, "3D")
    trumps.play_card(doc, 1, "KC")  # a trump on the second trick
    trumps.play_card(doc, 2, "4D")

    assert doc["tricks_won"] == [1, 1, 0]
    # The dog is back in. Seat 2 took no trick, and a 2-card hand is too late for a dog's chance
    assert doc["status"] == ["in", "in", "out"]


def test_the_player_on_the_dogs_left_leads_after_the_dog_wins() -> None:
    doc = started(
        3,
        [["AH", "3D", "5D"], ["KC"], ["2H", "4D", "6D"]],
        status=["in", "dog", "in"],
        used_dog=[False, True, False],
        dealer=2,
        trumps="C",
    )
    trumps.play_card(doc, 0, "AH")
    trumps.play_card(doc, 1, "KC")
    trumps.play_card(doc, 2, "2H")

    assert doc["last_trick"]["winner"] == 1 and doc["turn"] == 2 and doc["order"] == [2, 0]


def test_a_blind_dogs_chance_is_hidden_from_its_holder(fresh_store: SqliteStore) -> None:
    game, keys = table(2, 1)
    doc = fresh_store.get(game)
    seats = seat_keys(game, keys)
    blind_seat = next(seat for seat in seats if seat != 0)
    others = [seat for seat in range(3) if seat != blind_seat]
    doc.update(
        phase="play",
        status=[trumps.BLIND if seat == blind_seat else trumps.IN for seat in range(3)],
        used_dog=[seat == blind_seat for seat in range(3)],
        hand_size=5,
        trumps="S",
        tricks_won=[0, 0, 0],
        tricks_played=0,
    )
    doc["hands"] = [["QC"] if seat == blind_seat else [] for seat in range(3)]
    doc["hands"][others[0]] = ["AH", "KH", "QH", "JH", "10H"]
    doc["hands"][others[1]] = ["AD", "KD", "QD", "JD", "10D"]
    trumps.begin_trick(doc, blind_seat)
    assert fresh_store.update(doc, doc["version"])

    view = state(game, seats[blind_seat])
    assert view["blind"] is True and view["hand"] == [] and view["legal"] == []
    assert view["can_hold"] is True and view["seats"][blind_seat]["cards"] == 1
    assert "QC" not in json.dumps(view)

    request = {"op": "act", "game": game, "key": seats[blind_seat], "version": view["version"]}
    played = ok(request | {"action": {"type": "play"}})["view"]
    shown = played["trick"] + (played["last_trick"] or {}).get("plays", [])
    assert {"seat": blind_seat, "card": "QC"} in shown, "once played, everyone sees it"


def test_the_last_hand_decides_the_game() -> None:
    doc = started(3, [["2H"], ["AH"], ["3H"]], dealer=2, hand_size=1, trumps="S")
    for seat, card in ((0, "2H"), (1, "AH"), (2, "3H")):
        trumps.play_card(doc, seat, card)

    assert doc["phase"] == "game_over" and doc["winner"] == 1 and doc["games_played"] == 1


def test_being_the_only_one_left_wins() -> None:
    doc = end_hand(4, ["in", "in"], [4, 0])
    assert doc["phase"] == "game_over" and doc["winner"] == 0 and doc["status"] == ["in", "out"]


def play_out(game: str, keys: list[str], store: SqliteStore, rng: random.Random) -> dict[str, Any]:
    """Play random legal moves for every person until the game ends, checking it as it goes."""
    seats = seat_keys(game, keys)
    sizes: list[int] = []
    for _ in range(5000):
        view = state(game, keys[0])
        doc = store.get(game)
        if doc["phase"] in ("trumps", "play"):
            held = [card for hand in doc["hands"] for card in hand]
            assert len(held) == len(set(held)), "no card is in two hands"
            left = doc["hand_size"] - doc["tricks_played"]
            played = {play["seat"] for play in doc["trick"]}
            for seat, status in enumerate(doc["status"]):
                if status == trumps.IN:
                    assert len(doc["hands"][seat]) == left - (seat in played)
                elif status == trumps.OUT:
                    assert doc["hands"][seat] == []
                else:
                    assert len(doc["hands"][seat]) <= 1
            if not sizes or sizes[-1] != doc["hand_size"]:
                sizes.append(doc["hand_size"])

        if view["phase"] == "game_over":
            assert sizes == list(range(7, 7 - len(sizes), -1)), "one card fewer each hand"
            return view
        if view["phase"] == "hand_over":
            for key in rng.sample(keys, len(keys)):
                ok({"op": "next", "game": game, "key": key, "hand_number": view["hand_number"]})
            assert state(game, keys[0])["hand_number"] == view["hand_number"] + 1
            continue

        seat = view["turn"]
        assert view["seats"][seat]["kind"] == "human"
        mine = state(game, seats[seat])
        request = {"op": "act", "game": game, "key": seats[seat], "version": mine["version"]}
        if mine["phase"] == "trumps":
            action: dict[str, Any] = {"type": "trumps", "suit": rng.choice("SHDC")}
        elif mine["can_hold"] and rng.random() < 0.6:
            action = {"type": "hold"}
        elif mine["blind"]:
            action = {"type": "play"}
        else:
            illegal = [card for card in mine["hand"] if card not in mine["legal"]]
            if illegal:
                refused = call(request | {"action": {"type": "play", "card": illegal[0]}})
                assert refused[0] == 400 and "follow suit" in refused[1]["error"]
            action = {"type": "play", "card": rng.choice(mine["legal"])}
        ok(request | {"action": action})
    raise AssertionError("The game did not finish")


@pytest.mark.parametrize(
    ("people", "bots", "seed"),
    [(2, 2, 0), (1, 1, 1), (2, 0, 2), (1, 6, 3), (4, 3, 4), (7, 0, 5), (3, 1, 6), (3, 1, 7)],
)
def test_full_games_play_to_the_end(
    people: int, bots: int, seed: int, fresh_store: SqliteStore
) -> None:
    random.seed(seed)
    game, keys = table(people, bots)

    final = play_out(game, keys, fresh_store, random.Random(seed))

    assert final["winner"] is not None and final["seats"][final["winner"]]["status"] == "in"
    assert len(final["seats"]) == people + bots
    record = fresh_store.decisions(game)
    assert record and all({"choice", "agent", "trumps", "hand_size"} <= set(e) for e in record)
    assert len(json.dumps(fresh_store.get(game))) < 6000, "the game document stays small"

    for key in keys:
        ok({"op": "again", "game": game, "key": key, "games_played": final["games_played"]})
    again = state(game, keys[0])
    assert again["hand_size"] == 7 and again["hand_number"] == 1
    assert all(seat["status"] == "in" for seat in again["seats"])


def test_agents_alone_finish_a_game() -> None:
    random.seed(9)
    wins: dict[int, int] = {}
    for _ in range(200):
        doc = trumps.new_game({"name": "Ann", "bots": 3})
        doc["seats"] = [{"name": f"Agent {seat}", "kind": "bot"} for seat in range(4)]
        trumps.begin_game(doc)
        assert doc["phase"] == "game_over" and doc["hand_number"] <= 7
        wins[doc["winner"]] = wins.get(doc["winner"], 0) + 1
    assert sorted(wins) == [0, 1, 2, 3], "every seat wins sometimes"
