import json
import os
import random
import re
import sys
from pathlib import Path
from typing import Any

import pytest

os.environ["TRACKER_TOKEN"] = "test-token"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tracker"))

import blob  # noqa: E402
import handler as tracker  # noqa: E402
import rooms  # noqa: E402
from rooms import GameError  # noqa: E402
from store import MemoryStore  # noqa: E402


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
    created = ok({"op": "create", "kind": "blob", "name": "Ann", "bots": bots})
    game: str = created["game"]
    keys: list[str] = [created["key"]]
    for index in range(1, people):
        request = {"op": "join", "game": game, "code": created["view"]["join"]}
        keys.append(ok(request | {"name": f"P{index + 1}"})["key"])
    ok({"op": "start", "game": game, "key": keys[0]})
    return game, keys


@pytest.fixture(autouse=True)
def fresh_store(monkeypatch: pytest.MonkeyPatch) -> MemoryStore:
    store = MemoryStore()
    monkeypatch.setattr(tracker, "STORE", store)
    monkeypatch.setattr(rooms, "AGENT_TURN_SECONDS", 0)  # See test_agent_turns.py for the wait
    return store


def dealt(hands: list[list[str]], trumps: str | None = None, **fields: Any) -> dict[str, Any]:
    """A game of people only, with exact hands. Seat 0 bids and leads first; the last seat deals."""
    players = len(hands)
    doc = blob.new_game({"name": "P0", "bots": 0})
    doc["people"] = [{"name": f"P{s}", "key": f"k{s}", "seat": s} for s in range(players)]
    doc["seats"] = [{"name": f"P{seat}", "kind": "human"} for seat in range(players)]
    doc.update(
        phase="bid",
        hand_number=1,
        hand_size=len(hands[0]),
        dealer=players - 1,
        trumps=trumps,
        hands=[list(hand) for hand in hands],
        bids=[None] * players,
        tricks_won=[0] * players,
        turn=0,
    )
    doc.update(fields)
    return doc


def bid_all(doc: dict[str, Any], bids: list[int]) -> None:
    for seat, bid in enumerate(bids):
        blob.act(doc, seat, {"type": "bid", "bid": bid})


def move_on(doc: dict[str, Any]) -> None:
    blob.advance(doc, {"hand_number": doc["hand_number"], "phase": doc["phase"]})


def test_waiting_room_and_limits() -> None:
    created = ok({"op": "create", "kind": "blob", "name": "Ann", "bots": 1})
    assert created["view"]["min_players"] == 3 and created["view"]["max_players"] == 7
    assert call({"op": "start", "game": created["game"], "key": created["key"]})[0] == 400
    assert call({"op": "create", "kind": "blob", "name": "Ann", "bots": 7})[0] == 400


def test_the_order_of_hands_trumps_and_dealers() -> None:
    doc = blob.new_game({"name": "Ann", "bots": 3})
    doc["seats"] = [{"name": f"P{seat}", "kind": "human"} for seat in range(4)]
    blob.begin_game(doc)
    first: int = doc["dealer"]
    seen = []
    while True:
        assert all(len(hand) == doc["hand_size"] for hand in doc["hands"])
        assert doc["turn"] == (doc["dealer"] + 1) % 4, "bidding starts on the dealer's left"
        seen.append((doc["hand_size"], doc["trumps"], (doc["dealer"] - first) % 4))
        while doc["phase"] == "bid":
            blob.make_bid(doc, doc["turn"], blob.allowed_bids(doc, doc["turn"])[0])
        assert doc["turn"] == (doc["dealer"] + 1) % 4, "so does the play"
        while doc["phase"] == "play":
            blob.play_card(doc, doc["turn"], blob.legal_cards(doc, doc["turn"])[0])
        if doc["phase"] == "game_over":
            break
        ended: int = doc["hand_number"]
        move_on(doc)
        if doc["phase"] == "scores":
            assert ended == 7
            move_on(doc)
        blob.advance(doc, {"hand_number": ended, "phase": "hand_over"})  # Too late: nothing changes
        assert doc["hand_number"] == ended + 1

    assert [size for size, _, _ in seen] == [7, 6, 5, 4, 3, 2, 1, 2, 3, 4, 5, 6, 7]
    assert [trumps for _, trumps, _ in seen] == [*"HCDS", None, *"HCDS", None, *"HCD"]
    assert [dealer for _, _, dealer in seen] == [index % 4 for index in range(13)]


def trumps_dealt(games: int = 1, **settings: Any) -> list[str | None]:
    """What was trumps in every hand of some games, played one after another by the same people."""
    doc = blob.new_game({"name": "Ann", "bots": 2} | settings)
    doc["seats"] = [{"name": f"P{seat}", "kind": "human"} for seat in range(3)]
    seen: list[str | None] = []
    for number in range(games):
        if number:
            blob.play_again(doc, number)
        else:
            blob.begin_game(doc)
        while doc["phase"] != "game_over":
            if doc["phase"] in blob.BETWEEN_HANDS:
                move_on(doc)
            elif doc["phase"] == "bid":
                blob.make_bid(doc, doc["turn"], blob.allowed_bids(doc, doc["turn"])[0])
            else:
                blob.play_card(doc, doc["turn"], blob.legal_cards(doc, doc["turn"])[0])
        assert [r["cards"] for r in doc["rounds"]] == blob.hand_sizes(doc)
        seen += [finished["trumps"] for finished in doc["rounds"]]
    return seen


def test_trumps_can_leave_out_no_trumps_or_be_random() -> None:
    random.seed(3)
    assert trumps_dealt(games=2) == [*"HCDS", None, *"HCDS", None, *"HCD"] * 2
    assert trumps_dealt(games=2, no_trumps=False) == [*"HCDSHCDSHCDSH"] * 2

    # Over 260 hands each choice comes up often, and the same one can come up twice running
    anything = trumps_dealt(games=20, random_trumps=True)
    assert set(anything) == {*"HCDS", None} and min(map(anything.count, anything)) > 30
    suits = trumps_dealt(games=20, random_trumps=True, no_trumps=False)
    assert set(suits) == set("HCDS") and min(map(suits.count, suits)) > 40
    assert any(a == b for a, b in zip(suits, suits[1:], strict=False))


def test_the_choices_for_a_new_game_are_checked(fresh_store: MemoryStore) -> None:
    create = {"op": "create", "kind": "blob", "name": "Ann", "bots": 2}
    usual = {"back_up": True, "random_trumps": False, "no_trumps": True, "blind": [4]}
    assert fresh_store.get(ok(create)["game"]).items() >= usual.items()
    chosen = {"back_up": False, "random_trumps": True, "no_trumps": False, "blind": [3, 4]}
    assert fresh_store.get(ok(create | chosen)["game"]).items() >= chosen.items()
    for blind in ([], [3], [4, 3, 4]):
        made = fresh_store.get(ok(create | {"blind": blind})["game"])
        assert made["blind"] == sorted(set(blind))

    bad: list[dict[str, Any]] = [{"random_trumps": "yes"}, {"no_trumps": 1}, {"back_up": None}]
    bad += [{"blind": blind} for blind in (True, 4, None, [5], ["4"], [[4]])]
    for choice in bad:
        assert call(create | choice)[0] == 400, choice


def test_a_game_can_end_after_the_hand_of_one() -> None:
    random.seed(5)
    assert trumps_dealt(games=2, back_up=False) == [*"HCDS", None, *"HC"] * 2

    doc = blob.new_game({"name": "Ann", "bots": 0, "back_up": False})
    doc["people"] = [{"name": f"P{s}", "key": f"k{s}", "seat": s} for s in range(3)]
    doc["seats"] = [{"name": f"P{seat}", "kind": "human"} for seat in range(3)]
    blob.begin_game(doc)
    while doc["phase"] != "game_over":
        assert doc["phase"] != "scores", "the final scores come next, so there are none before"
        view = blob.view(doc, 0)
        assert view["hand_sizes"] == [7, 6, 5, 4, 3, 2, 1] and not view["scores_next"]
        if doc["phase"] == "hand_over":
            move_on(doc)
        elif doc["phase"] == "bid":
            blob.make_bid(doc, doc["turn"], blob.allowed_bids(doc, doc["turn"])[0])
        else:
            blob.play_card(doc, doc["turn"], blob.legal_cards(doc, doc["turn"])[0])
    final = blob.view(doc, 0)
    assert len(final["rounds"]) == 7 and final["winners"]


@pytest.mark.parametrize("blind", [[], [3], [4], [3, 4]])
def test_which_hands_are_blind_can_be_chosen(blind: list[int]) -> None:
    pack = blob.full_pack()
    for size in (2, 3, 4, 5):
        hands = [pack[size * seat : size * (seat + 1)] for seat in range(3)]
        doc = dealt(hands, blind=blind)
        view = blob.view(doc, 0)
        assert view["hidden"] == ("blind" if size in blind else None)
        assert view["hand"] == ([] if size in blind else hands[0])
        # An agent bidding blind makes the same of any cards, because it cannot see them
        swapped = dealt([hands[1], hands[0], hands[2]], blind=blind)
        same = blob.judge("bid", blob.bid_options(doc, 0)) == blob.judge(
            "bid", blob.bid_options(swapped, 0)
        )
        assert same == (size in blind)


def test_the_page_and_the_tracker_use_the_same_order() -> None:
    script = (Path(blob.__file__).parent / "blob.js").read_text(encoding="utf-8")
    found = {
        name: json.loads(value)
        for name, value in re.findall(r"^const (HAND_SIZES|TRUMP_ORDER) = (\[.*\]);", script, re.M)
    }
    assert found == {"HAND_SIZES": [*blob.HAND_SIZES], "TRUMP_ORDER": [*blob.TRUMP_ORDER]}


def test_the_dealer_cannot_make_the_bids_add_up() -> None:
    hands = [["2H", "3H"], ["4H", "5H"], ["6H", "7H"]]
    doc = dealt(hands)
    bid_all(doc, [1, 0])
    assert blob.view(doc, 2)["blocked_bid"] == 1 and blob.allowed_bids(doc, 2) == [0, 2]
    with pytest.raises(GameError, match="add up"):
        blob.act(doc, 2, {"type": "bid", "bid": 1})
    blob.act(doc, 2, {"type": "bid", "bid": 2})
    assert doc["phase"] == "play"

    # Once the others have bid too many, the dealer may bid anything
    doc = dealt(hands)
    bid_all(doc, [2, 1])
    assert blob.allowed_bids(doc, 2) == [0, 1, 2]
    # Nobody else is held back, even if their bid makes the total
    assert blob.allowed_bids(dealt(hands), 0) == [0, 1, 2]


@pytest.mark.parametrize("bid", [-1, 3, "1", True, None, 1.0])
def test_bids_have_to_be_possible(bid: object) -> None:
    doc = dealt([["2H", "3H"], ["4H", "5H"], ["6H", "7H"]])
    with pytest.raises(GameError):
        blob.act(doc, 0, {"type": "bid", "bid": bid})
    with pytest.raises(GameError, match="Bid first"):
        blob.act(doc, 0, {"type": "play", "card": "2H"})
    with pytest.raises(GameError, match="not your turn"):
        blob.act(doc, 1, {"type": "bid", "bid": 1})


def test_a_blob_for_every_trick_you_are_out_by() -> None:
    doc = dealt([["AH", "KH"], ["2H", "3S"], ["4H", "5C"]], trumps="D")
    bid_all(doc, [0, 0, 1])
    with pytest.raises(GameError, match="follow suit"):
        blob.act(doc, 0, {"type": "play", "card": "AH"})
        blob.act(doc, 1, {"type": "play", "card": "3S"})
    for seat, card in [(1, "2H"), (2, "4H"), (0, "KH"), (1, "3S"), (2, "5C")]:
        blob.act(doc, seat, {"type": "play", "card": card})

    assert doc["phase"] == "hand_over"
    assert doc["rounds"] == [{"cards": 2, "trumps": "D", "bids": [0, 0, 1], "won": [2, 0, 0]}]
    assert blob.total_blobs(doc) == [2, 0, 1], "two over, spot on, one under"


def test_the_fewest_blobs_wins_and_a_tie_is_shared() -> None:
    before = {"cards": 7, "trumps": "H", "bids": [3, 1, 2], "won": [4, 1, 2]}
    doc = dealt([["AH"], ["2H"], ["3H"]], hand_number=13, rounds=[before])
    bid_all(doc, [1, 0, 1])
    for seat in range(3):
        blob.act(doc, seat, {"type": "play"})
    assert doc["phase"] == "game_over" and doc["games_played"] == 1
    assert blob.total_blobs(doc) == [1, 0, 1] and doc["winners"] == [1]

    doc = dealt([["AH"], ["2H"], ["3H"]], hand_number=13, rounds=[before])
    bid_all(doc, [1, 1, 1])
    for seat in range(3):
        blob.act(doc, seat, {"type": "play"})
    assert blob.total_blobs(doc) == [1, 1, 1] and doc["winners"] == [0, 1, 2]


def test_a_blind_hand_is_hidden_until_you_bid() -> None:
    doc = dealt([[f"{rank}{s}" for rank in (2, 5, 9, "K")] for s in "HCD"])
    before = blob.view(doc, 0)
    assert before["hidden"] == "blind" and before["hand"] == [] and before["cards"] == 4
    assert not any(f'"{card}"' in json.dumps(before) for hand in doc["hands"] for card in hand)

    blob.act(doc, 0, {"type": "bid", "bid": 1})
    assert blob.view(doc, 0)["hand"] == doc["hands"][0] and blob.view(doc, 0)["hidden"] is None
    assert blob.view(doc, 1)["hand"] == [], "the next player still has to bid blind"


def test_on_your_head_you_see_every_card_but_your_own() -> None:
    doc = dealt([["AH"], ["2H"], ["3H"]])
    for seat, own in enumerate(["AH", "2H", "3H"]):
        view = blob.view(doc, seat)
        assert view["hidden"] == "head" and f'"{own}"' not in json.dumps(view)
        shown = [s["card"] for s in view["seats"]]
        assert shown == [None if s == seat else c for s, c in enumerate(["AH", "2H", "3H"])]

    bid_all(doc, [0, 0, 0])
    assert blob.view(doc, 0)["hidden"] == "head", "it stays hidden until it is played"
    blob.act(doc, 0, {"type": "play"})
    assert blob.view(doc, 0)["trick"] == [{"seat": 0, "card": "AH"}]


def test_the_agent_only_uses_what_its_seat_can_see() -> None:
    # Blind: the same bid whatever it holds
    strong = dealt([["AH", "KH", "QH", "JH"], ["2C"] * 4, ["3C"] * 4], trumps="H")
    weak = dealt([["2H", "2D", "2S", "3D"], ["2C"] * 4, ["3C"] * 4], trumps="H")
    assert blob.agent_bid(strong, 0) == blob.agent_bid(weak, 0)
    # On its head: the same bid whatever its own card is, but not whatever the others show
    ace = dealt([["AH"], ["2C"], ["3C"]], trumps="H")
    two = dealt([["2D"], ["2C"], ["3C"]], trumps="H")
    beaten = dealt([["2D"], ["AH"], ["KH"]], trumps="H")
    assert blob.agent_bid(ace, 0) == blob.agent_bid(two, 0) == 1
    assert blob.agent_bid(beaten, 0) == 0


def test_the_agent_plays_to_its_bid() -> None:
    def lead_trick(bid: int) -> str:
        doc = dealt([["2C", "3C"], ["KH", "4H"], ["5H", "6D"]], trumps="S")
        doc.update(phase="play", bids=[1, bid, 1])
        doc["trick"] = [{"seat": 0, "card": "10H"}, {"seat": 2, "card": "5H"}]
        doc.update(turn=1, order=[0, 2, 1], index=2)
        return blob.agent_play(doc, 1)

    assert lead_trick(0) == "4H", "bid none: duck under the 10"
    assert lead_trick(1) == "KH", "bid one: take it"


def test_the_agent_throws_away_good_cards_once_it_has_its_tricks() -> None:
    def thrown(need: int) -> str:
        doc = dealt([["2H", "4H"], ["AC", "3C"], ["5H", "6D"]], trumps="S")
        doc.update(phase="play", bids=[1, need, 1], order=[0, 1, 2], index=1, turn=1)
        doc["trick"] = [{"seat": 0, "card": "4H"}]
        return blob.agent_play(doc, 1)

    assert thrown(0) == "AC", "it cannot follow suit, so the ace goes"
    assert thrown(1) == "3C", "it still needs the ace"


def test_the_agent_reads_the_other_bids() -> None:
    def favourite_bids(bids: list[int]) -> int:
        """What the last player to bid would like to bid, added up over many hands."""
        random.seed(4)
        total = 0
        for _ in range(60):
            pack = blob.full_pack()
            random.shuffle(pack)
            hands = [pack[5 * seat : 5 * seat + 5] for seat in range(4)]
            options = blob.bid_options(dealt(hands, trumps="C", bids=[*bids, None]), 3)
            blobs_for = blob.judge("bid", options)
            total += min(blobs_for, key=lambda bid: blobs_for[bid])
        return total

    # Losing them: few tricks are wanted, so some will come whether you like it or not.
    # Fighting for them: more are wanted than there are, so fewer will come your way.
    assert favourite_bids([0, 0, 1]) > favourite_bids([1, 1, 1]) > favourite_bids([2, 2, 2])

    doc = dealt([["2H"]] * 4, bids=[1, 0, 2, None], tricks_won=[0, 0, 2, 0])
    keen = [blob.keenness(doc, seat) for seat in range(4)]
    assert keen[0] > keen[3] > keen[1] == keen[2], "those with their tricks stop fighting"


def test_the_agent_never_uses_cards_it_cannot_see() -> None:
    """Swapping round what the others hold changes nothing about what the agent makes of it."""
    rng = random.Random(6)
    for _ in range(30):
        pack = blob.full_pack()
        rng.shuffle(pack)
        mine, others = pack[:5], pack[5:]
        judged = []
        for _ in range(2):
            rng.shuffle(others)
            doc = dealt([others[:5], mine, others[5:10]], trumps="H", bids=[1, None, None])
            bids = blob.judge("bid", blob.bid_options(doc, 1))
            doc.update(phase="play", bids=[1, 2, 1], order=[1, 2, 0], index=0, turn=1)
            judged.append((bids, blob.judge("play", blob.play_options(doc, 1))))
        assert judged[0] == judged[1]


def test_every_agent_has_its_own_judgement(fresh_store: MemoryStore) -> None:
    random.seed(2)
    game, keys = table(1, 4)
    doc = fresh_store.get(game)
    sharpest, _, sloppiest = blob.JUDGEMENT_ERRORS[5]
    assert len(set(doc["errors"])) > 1
    assert all(sharpest <= error <= sloppiest for error in doc["errors"])
    assert "errors" not in state(game, keys[0]), "nobody is told how good an agent is"

    before = list(doc["errors"])
    doc.update(phase="game_over", games_played=1)
    blob.play_again(doc, 1)
    assert doc["errors"] == before, "the same agents stay for another game"


@pytest.mark.parametrize("players", [3, 4, 5, 6, 7])
def test_most_agents_are_close_to_typical(players: int) -> None:
    random.seed(players)
    sharpest, typical, sloppiest = blob.JUDGEMENT_ERRORS[players]
    levels = [blob.agent_level(players) for _ in range(4000)]
    assert all(sharpest <= level <= sloppiest for level in levels)

    def share_within(part: float) -> float:
        low = typical - part * (typical - sharpest)
        high = typical + part * (sloppiest - typical)
        return sum(low <= level <= high for level in levels) / len(levels)

    # A bell curve with its ends at three standard deviations
    assert 0.62 < share_within(1 / 3) < 0.76
    assert 0.92 < share_within(2 / 3) < 0.98


@pytest.mark.parametrize("players", [3, 4, 5, 6, 7])
def test_agents_average_about_8_blobs(players: int) -> None:
    random.seed(players)
    totals: list[int] = []
    for _ in range(25):
        doc = blob.new_game({"name": "Ann", "bots": 2})
        doc["seats"] = [{"name": f"Agent {seat}", "kind": "bot"} for seat in range(players)]
        blob.begin_game(doc)
        while doc["phase"] != "game_over":
            move_on(doc)
        totals += blob.total_blobs(doc)
    assert 7 <= sum(totals) / len(totals) <= 9


@pytest.mark.parametrize(
    ("people", "bots", "seed"),
    [(1, 2, 0), (3, 0, 1), (2, 2, 2), (1, 4, 3), (4, 2, 4), (1, 6, 5), (5, 2, 6)],
)
def test_full_games_play_to_the_end(
    people: int, bots: int, seed: int, fresh_store: MemoryStore
) -> None:
    random.seed(seed)
    rng = random.Random(seed)
    game, keys = table(people, bots)
    seats = {state(game, key)["you"]: key for key in keys}

    for _ in range(2000):
        view = state(game, keys[0])
        doc = fresh_store.get(game)
        if view["phase"] == "game_over":
            break
        shown = view["phase"] == "scores"
        assert bool(view["rounds"]) == shown, "the scores are only out on the doors and at the end"
        assert all((seat["blobs"] is not None) == shown for seat in view["seats"])
        if view["phase"] in blob.BETWEEN_HANDS:
            assert sum(doc["rounds"][-1]["won"]) == doc["hand_size"]
            assert sum(doc["rounds"][-1]["bids"]) != doc["hand_size"], "someone always blobs"
            for key in rng.sample(keys, len(keys)):  # Everyone taps at once
                seen = {name: view[name] for name in ("hand_number", "phase")}
                ok({"op": "next", "game": game, "key": key} | seen)
            after = state(game, keys[0])
            if view["phase"] == "hand_over" and view["hand_number"] == 7:
                assert view["scores_next"] and after["phase"] == "scores"
                assert len(after["rounds"]) == 7
            else:
                assert after["hand_number"] == view["hand_number"] + 1
            continue

        for seat, key in seats.items():
            text = json.dumps(state(game, key) | {"hand": [], "legal": []})
            private = [c for s, hand in enumerate(doc["hands"]) for c in hand if s != seat]
            if doc["hand_size"] == 1:
                private = doc["hands"][seat]  # The only card this player may not see
            assert not any(f'"{card}"' in text for card in private)

        mine = state(game, seats[view["turn"]])
        if mine["phase"] == "bid":
            bids = [b for b in range(mine["hand_size"] + 1) if b != mine["blocked_bid"]]
            action: dict[str, Any] = {"type": "bid", "bid": rng.choice(bids)}
        elif mine["hidden"]:
            action = {"type": "play"}
        else:
            action = {"type": "play", "card": rng.choice(mine["legal"])}
        request = {"op": "act", "game": game, "key": seats[view["turn"]], "action": action}
        ok(request | {"version": mine["version"]})
    else:
        raise AssertionError("The game did not finish")

    assert len(view["rounds"]) == 13
    totals = [seat["blobs"] for seat in view["seats"]]
    assert view["winners"] == [s for s, total in enumerate(totals) if total == min(totals)]
    assert len(json.dumps(doc)) < 6000, "the game document stays small"
    record = fresh_store.records[game]
    assert {entry["type"] for entry in record} == {"bid", "play"}

    for key in keys:
        ok({"op": "again", "game": game, "key": key, "games_played": view["games_played"]})
    again = state(game, keys[0])
    assert again["hand_number"] == 1 and again["rounds"] == []


def test_agents_bid_and_play_better_than_chance() -> None:
    random.seed(3)
    agents = others = 0
    for number in range(12):
        doc = blob.new_game({"name": "Ann", "bots": 3})
        doc["seats"] = [{"name": f"P{seat}", "kind": "human"} for seat in range(4)]
        blob.begin_game(doc)
        guesser = number % 4
        while doc["phase"] != "game_over":
            seat = doc["turn"]
            if doc["phase"] in blob.BETWEEN_HANDS:
                move_on(doc)
            elif doc["phase"] == "bid":
                guess = random.choice(blob.allowed_bids(doc, seat))
                blob.make_bid(doc, seat, guess if seat == guesser else blob.agent_bid(doc, seat))
            else:
                guess = random.choice(blob.legal_cards(doc, seat))
                blob.play_card(doc, seat, guess if seat == guesser else blob.agent_play(doc, seat))
        totals = blob.total_blobs(doc)
        others += totals[guesser]
        agents += (sum(totals) - totals[guesser]) / 3
    assert agents * 1.5 < others
