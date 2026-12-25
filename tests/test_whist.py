import json
import os
import random
import re
import sys
from functools import cache
from pathlib import Path
from typing import Any

import pytest

os.environ["TRACKER_TOKEN"] = "test-token"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tracker"))

import handler as tracker  # noqa: E402
import money  # noqa: E402
import rooms  # noqa: E402
import trumps  # noqa: E402
import whist  # noqa: E402
import whist_agent as agent  # noqa: E402
from rooms import GameError  # noqa: E402
from store import SqliteStore  # noqa: E402

CARD: re.Pattern[str] = re.compile(r'"((?:10|[2-9JQKA])[SHDC])"')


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


@pytest.fixture(autouse=True)
def fresh_store(monkeypatch: pytest.MonkeyPatch) -> SqliteStore:
    store = SqliteStore()
    monkeypatch.setattr(tracker, "STORE", store)
    monkeypatch.setattr(rooms, "AGENT_TURN_SECONDS", 0)  # See test_agent_turns.py for the wait
    # A slow machine makes fewer guesses, but the tests want the same answer every time
    monkeypatch.setattr(agent, "SECONDS", 60)
    monkeypatch.setattr(agent, "GUESSES", 20)
    return store


def people_only(count: int = 13) -> dict[str, Any]:
    """A game between two people that has just been dealt."""
    doc = whist.new_game({"name": "P0", "bots": 0, "count": count})
    doc["people"].append({"name": "P1", "key": "k1"})
    whist.start(doc, rooms.HOST)
    return doc


def position(hands: list[list[str]], pile: list[str], **fields: Any) -> dict[str, Any]:
    """A game between two people, put into an exact position with the first of them to lead. The
    last card in the pile is the one face up."""
    doc = people_only(fields.pop("count", 13))
    played: int = 26 - len(pile) // 2 - len(hands[0])
    doc.update(hands=[list(hand) for hand in hands], pile=list(pile), turn=0, trumps="S")
    doc.update({"tricks_played": played} | fields)
    return doc


def play(doc: dict[str, Any], *cards: str) -> None:
    for card in cards:
        whist.act(doc, doc["turn"], {"type": "play", "card": card})


def play_on(doc: dict[str, Any], rng: random.Random, tricks: int = 26) -> None:
    """Play random cards for both people, until so many tricks have been played."""
    while doc["phase"] == "play" and doc["tricks_played"] < tricks:
        whist.play_card(doc, doc["turn"], rng.choice(trumps.legal_cards(doc, doc["turn"])))


# --- the room ---


def test_waiting_room_and_limits() -> None:
    new = {"op": "create", "kind": "whist", "name": "Ann"}
    alone = ok(new | {"bots": 0})
    assert alone["view"]["max_players"] == alone["view"]["min_players"] == 2
    assert call({"op": "start", "game": alone["game"], "key": alone["key"]})[0] == 400
    assert call(new | {"bots": 2})[0] == 400
    for count in (0, 14, "13", None, 26.5):
        assert call(new | {"count": count})[0] == 400, count

    full = ok(new | {"count": 26})
    assert full["view"]["bots"] == 1, "an agent unless they ask for a person"
    join = {"op": "join", "game": full["game"], "code": full["view"]["join"], "name": "Ben"}
    assert "full" in call(join)[1]["error"]


def test_a_whole_game_against_the_agent(fresh_store: SqliteStore) -> None:
    rng = random.Random(4)
    made = ok({"op": "create", "kind": "whist", "name": "Ann", "bots": 1})
    who = {"game": made["game"], "key": made["key"]}
    view = ok(who | {"op": "start"})["view"]
    choices = 0
    while view["phase"] == "play":
        assert view["turn"] == view["you"], "the agent has played"
        choices += len(view["legal"]) > 1
        action = {"type": "play", "card": rng.choice(view["legal"])}
        view = ok(who | {"op": "act", "version": view["version"], "action": action})["view"]
    assert sum(seat["tricks"] for seat in view["seats"]) == 13
    assert view["hand"] == [] and view["pile"] == 0

    decisions = fresh_store.decisions(made["game"])
    assert len(decisions) == choices, "every real choice is kept, beside what the agent would do"
    assert all(d["agent"] in d["hand"] and d["choice"] in d["hand"] for d in decisions)

    again = ok(who | {"op": "again", "games_played": 1})["view"]
    assert again["phase"] == "play" and again["pile"] >= 24


# --- the rules ---


def test_the_deal() -> None:
    random.seed(1)
    firsts = set()
    for _ in range(50):
        doc = people_only()
        assert [len(hand) for hand in doc["hands"]] == [13, 13] and len(doc["pile"]) == 26
        assert len({card for part in [*doc["hands"], doc["pile"]] for card in part}) == 52
        view = whist.view(doc, 0)
        assert view["up"] == doc["pile"][-1] and view["trumps"] == view["up"][-1]
        firsts.add(doc["turn"])
    assert firsts == {0, 1}, "either player can be the first to lead"


def test_the_winner_takes_the_face_up_card_and_the_loser_the_next() -> None:
    doc = position([["9H", "2C"], ["KH", "3C"]], ["4D", "5D", "6D", "AS"])
    play(doc, "9H", "KH")
    assert sorted(doc["hands"][1]) == ["3C", "AS"] and sorted(doc["hands"][0]) == ["2C", "6D"]
    assert doc["turn"] == 1, "the winner leads"
    assert whist.view(doc, 0)["up"] == "5D" and whist.view(doc, 0)["pile"] == 2
    assert whist.view(doc, 0)["trumps"] == "S", "trumps stay as they were"


def test_players_have_to_follow_suit_even_while_there_is_a_pile() -> None:
    doc = position([["9H", "2C"], ["KH", "3S"]], ["6D", "AS"])
    play(doc, "9H")
    assert whist.view(doc, 1)["legal"] == ["KH"] and whist.view(doc, 0)["legal"] == []
    with pytest.raises(GameError, match="follow suit"):
        play(doc, "3S")
    with pytest.raises(GameError, match="not in your hand"):
        play(doc, "9H")
    with pytest.raises(GameError, match="not your turn"):
        whist.act(doc, 0, {"type": "play", "card": "2C"})


@pytest.mark.parametrize(
    ("led", "reply", "winner"),
    [("9H", "10H", 1), ("9H", "8H", 0), ("9H", "AC", 0), ("9H", "2S", 1), ("3S", "2S", 0)],
)
def test_who_wins_a_trick(led: str, reply: str, winner: int) -> None:
    doc = position([[led, "4D"], [reply, "5D"]], [])
    play(doc, led, reply)
    assert doc["tricks"] == [1 - winner, winner] and doc["turn"] == winner


def test_a_new_card_is_sorted_into_the_hand() -> None:
    doc = position([["AS", "4D", "2D"], ["3D", "5C", "6C"]], ["7C", "8H", "9H", "10H"])
    play(doc, "2D", "3D")
    assert doc["hands"][0] == ["AS", "9H", "4D"] or doc["hands"][0] == ["9H", "AS", "4D"]
    for hand in doc["hands"]:
        assert hand == trumps.sort_hand(hand)


@pytest.mark.parametrize(("count", "first_half"), [(13, None), (26, 0)])
def test_which_tricks_count(count: int, first_half: int | None) -> None:
    rng = random.Random(count)
    for _ in range(20):
        doc = people_only(count)
        assert whist.view(doc, 0)["seats"][0]["tricks"] == first_half
        play_on(doc, rng, 13)
        assert sum(doc["tricks"]) == count - 13
        won = [seat["tricks"] for seat in whist.view(doc, 1)["seats"]]
        assert won == doc["tricks"], "from the second half on they are shown either way"
        play_on(doc, rng)
        assert sum(doc["tricks"]) == count and doc["phase"] == "game_over"
        most = max(doc["tricks"])
        assert doc["winners"] == [seat for seat in (0, 1) if doc["tricks"][seat] == most]
        assert len(doc["history"]) == 26


def test_thirteen_each_is_a_draw() -> None:
    doc = position([["2H"], ["3H"]], [], count=26, tricks=[13, 12])
    play(doc, "2H", "3H")
    assert doc["winners"] == [0, 1] and doc["phase"] == "game_over"
    assert whist.view(doc, 0)["winners"] == [0, 1]


def test_the_lead_changes_hands_for_the_next_game() -> None:
    doc = people_only()
    for games in range(1, 5):
        first = doc["first"]
        play_on(doc, random.Random(games))
        whist.play_again(doc, games)
        assert doc["first"] == doc["turn"] == 1 - first
        whist.play_again(doc, games)  # Both players ask
        assert doc["tricks_played"] == 0 and doc["games_played"] == games


# --- money ---


def paying(kinds: list[str], agents: bool) -> dict[str, Any]:
    prices = money.PRICES["whist"]
    seats = [{"kind": kind} for kind in kinds]
    return {"kind": "whist", "seats": seats, "money": {"prices": prices, "agents": agents}}


def test_what_it_costs_and_who_gets_the_pot() -> None:
    doc = paying(["human", "human"], False)
    assert money.costs(doc, 0) == [("start", 1, 20)] and money.pot(doc) == 40
    assert money.shares(doc | {"winners": [1]}) == {1: 40}
    assert money.shares(doc | {"winners": [0, 1]}) == {0: 20, 1: 20}, "a draw shares it"


def test_the_pot_against_an_agent() -> None:
    free, pays = paying(["human", "bot"], False), paying(["human", "bot"], True)
    assert money.shares(free | {"winners": [1]}) is None, "it goes back to the person"
    assert money.shares(free | {"winners": [0, 1]}) == {0: 20}
    assert money.shares(pays | {"winners": [0]}) == {0: 40}
    assert money.shares(pays | {"winners": [0, 1]}) == {0: 20, 1: 20}


# --- what players are told ---


def test_a_view_only_has_the_cards_in_sight() -> None:
    rng = random.Random(8)
    missed = 0
    for _ in range(12):
        doc = people_only(rng.choice(whist.COUNTS))
        while doc["phase"] == "play":
            for person in (0, 1):
                view = whist.view(doc, person)
                last = doc["last_trick"]
                table = doc["trick"] or (last["plays"] if last else [])
                in_sight = {*doc["hands"][person], *(p["card"] for p in table), *doc["pile"][-1:]}
                if view["missed"]:
                    # Only shown to someone whose phone could have missed the end of the trick:
                    # they led to it, and the other player won it and has led again
                    missed += 1
                    assert view["turn"] == person and last["winner"] == 1 - person
                    assert last["plays"][0]["seat"] == person and len(doc["trick"]) == 1
                    in_sight |= {p["card"] for p in last["plays"]}
                assert set(CARD.findall(json.dumps(view))) == in_sight
                assert view["drawn"] is None or view["drawn"] in doc["hands"][person]
                assert view["trick"] == table
                assert view["taken_by"] == (last["winner"] if last and not doc["trick"] else None)
            whist.play_card(doc, doc["turn"], rng.choice(trumps.legal_cards(doc, doc["turn"])))
    assert missed > 20


def test_nobody_is_told_what_the_loser_drew() -> None:
    doc = position([["9H", "2C"], ["KH", "3C"]], ["4D", "5D", "6D", "AS"])
    play(doc, "9H", "KH")
    winner, loser = whist.view(doc, 1), whist.view(doc, 0)
    assert loser["drawn"] == "6D" and '"6D"' not in json.dumps(winner)
    assert winner["drawn"] == "AS" and '"AS"' not in json.dumps(loser), "it has left the table"


# --- the agent ---


def brute_force(leader: list[int], other: list[int]) -> int:
    """The tricks the leader takes if both sides play perfectly, by trying every card."""

    @cache
    def best(mine: tuple[int, ...], theirs: tuple[int, ...]) -> int:
        most: int = 0
        for led in mine:
            worst: int = len(mine)
            for reply in [card for card in theirs if card // 13 == led // 13] or theirs:
                rest = tuple(c for c in mine if c != led), tuple(c for c in theirs if c != reply)
                lost: bool = agent.takes(reply, led)
                took: int = len(mine) - 1 - best(rest[1], rest[0]) if lost else 1 + best(*rest)
                worst = min(worst, took)
            most = max(most, worst)
        return most

    return best(tuple(leader), tuple(other))


def bits(cards: list[int]) -> int:
    return sum(1 << card for card in cards)


def test_the_second_half_is_worked_out_exactly() -> None:
    rng = random.Random(2)
    for _ in range(300):
        size = rng.randint(1, 5)
        # Often only low cards, so that there are longer suits
        pack = [card for card in range(52) if card % 13 < rng.choice([5, 13])]
        cards = rng.sample(pack, 2 * size)
        mine, theirs = cards[:size], cards[size:]
        state = agent.position(bits(mine), bits(theirs))
        assert agent.most_tricks(state, size, {}) == brute_force(mine, theirs)


def test_in_the_second_half_the_agent_takes_every_trick_it_can() -> None:
    rng = random.Random(3)
    for _ in range(60):
        doc = people_only()
        play_on(doc, rng, 21)
        seat = doc["turn"]
        hands = [[agent.number_of(c, doc["trumps"]) for c in hand] for hand in doc["hands"]]
        expected = brute_force(hands[seat], hands[1 - seat])
        before = doc["tricks"][seat]
        while doc["phase"] == "play":
            turn = doc["turn"]
            legal = trumps.legal_cards(doc, turn)
            card = whist.agent_play(doc, turn) if turn == seat else rng.choice(legal)
            whist.play_card(doc, turn, card)
        assert doc["tricks"][seat] - before >= expected


def test_the_agent_works_out_only_what_it_could_have_seen() -> None:
    rng = random.Random(5)
    for _ in range(40):
        doc = people_only()
        while doc["phase"] == "play":
            seat = doc["turn"]
            table = agent.work_out(whist.seen_by(doc, seat))

            def number(card: str, suit: str = doc["trumps"]) -> int:
                return agent.number_of(card, suit)

            theirs = bits([number(card) for card in doc["hands"][1 - seat]])
            pile = bits([number(card) for card in doc["pile"][:-1]])
            assert table.mine == bits([number(card) for card in doc["hands"][seat]])
            assert table.theirs & ~theirs == 0, "the cards it saw them take, which they still hold"
            assert table.unseen == (theirs | pile) & ~table.theirs
            assert table.unknown == (theirs & ~table.theirs).bit_count()
            for index, suit in enumerate(agent.SUIT_BITS):
                assert (theirs & ~table.theirs & suit).bit_count() <= table.most[index]
            if not doc["pile"]:
                assert table.theirs | table.unseen == theirs, "nothing is left to guess"
            whist.play_card(doc, seat, rng.choice(trumps.legal_cards(doc, seat)))


def test_the_agent_cannot_tell_hidden_cards_apart() -> None:
    """Swap cards it has not seen between the other hand and the pile: it plays the same card."""
    rng = random.Random(6)
    swapped = 0
    for _ in range(25):
        doc = people_only(rng.choice(whist.COUNTS))
        play_on(doc, rng, rng.randrange(13))
        seat = doc["turn"]
        chosen = whist.agent_play(doc, seat)
        seen = {trick[3] for trick in doc["history"]}
        other, pile = doc["hands"][1 - seat], doc["pile"]
        for place, card in enumerate(other):
            if card not in seen and len(pile) > 1:
                there = rng.randrange(len(pile) - 1)
                other[place], pile[there] = pile[there], other[place]
                swapped += 1
        rng.shuffle(other)
        assert whist.agent_play(doc, seat) == chosen
    assert swapped > 100


def test_the_guesses_fit_what_the_other_player_has_shown() -> None:
    # They threw a club on a heart, and have drawn one card since that nobody saw
    doc = position([["9H", "4H", "2C"], ["3C", "7C", "8C"]], ["4D", "5D", "6D", "AD"], trumps="S")
    play(doc, "9H", "3C")
    table = agent.work_out(whist.seen_by(doc, 0))
    hearts = agent.number_of("2H", "S") // 13
    assert table.most[hearts] == 1
    rng = random.Random(1)
    for _ in range(50):
        hand, pile = agent.guess(table, list(agent.each(table.unseen)), rng)
        assert (hand & agent.SUIT_BITS[hearts]).bit_count() <= 1
        assert hand.bit_count() == table.unknown + table.theirs.bit_count()
        assert len(pile) + table.unknown == table.unseen.bit_count()


def test_the_agent_goes_for_good_cards_and_leaves_bad_ones() -> None:
    mine = ["AH", "3H", "KD", "8D", "4D", "QC", "9C", "5C", "10S", "6S", "2S", "7C", "3D"]
    rest = [card for card in trumps.full_pack() if card not in mine and card not in ("9H", "2D")]
    for up, plays in (("AS", "AH"), ("2D", "3H")):
        others = [card for card in rest if card != up]
        random.Random(1).shuffle(others)
        doc = position([["9H", *others[:12]], mine], [*others[12:37], up])
        play(doc, "9H")
        assert whist.agent_play(doc, 1) == plays, up


@pytest.mark.parametrize("count", whist.COUNTS)
def test_the_agent_beats_random_play(count: int) -> None:
    rng = random.Random(count)
    random.seed(count)
    won = 0.0
    for game in range(16):
        doc = people_only(count)
        while doc["phase"] == "play":
            seat = doc["turn"]
            legal = trumps.legal_cards(doc, seat)
            chosen = whist.agent_play(doc, seat) if seat == game % 2 else rng.choice(legal)
            whist.play_card(doc, seat, chosen)
        won += (game % 2 in doc["winners"]) / len(doc["winners"])
    assert won >= 13
