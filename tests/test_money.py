import json
import os
import random
import sys
from pathlib import Path
from typing import Any

import pytest

os.environ["TRACKER_TOKEN"] = "test-token"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tracker"))

import accounts  # noqa: E402
import blob  # noqa: E402
import handler as tracker  # noqa: E402
import money  # noqa: E402
import rooms  # noqa: E402
import trumps  # noqa: E402
from store import SqliteStore  # noqa: E402

KINDS: tuple[str, ...] = ("stopbus", "trumps", "sevens", "blob", "whist")
DAY: int = 24 * 60 * 60


class Clock:
    def __init__(self) -> None:
        self.now: float = 1_800_000_000.0

    def time(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def store(monkeypatch: pytest.MonkeyPatch) -> SqliteStore:
    fresh = SqliteStore()
    for index in range(8):
        about = {"who": account(index), "at": 0}
        fresh.record(
            [
                about | {"t": "account", "name": f"P{index}"},
                about | {"t": "loan", "amount": accounts.LOAN, "why": "start"},
            ]
        )
    monkeypatch.setattr(tracker, "STORE", fresh)
    monkeypatch.setattr(rooms, "AGENT_TURN_SECONDS", 0)  # See test_agent_turns.py for the wait
    return fresh


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fixed = Clock()
    monkeypatch.setattr(money, "time", fixed)
    return fixed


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


def account(index: int) -> str:
    return f"account-{index}"


def table(kind: str, people: int, bots: int, **settings: Any) -> tuple[str, list[str]]:
    """A game for money that has started, with as many of these players as it has room for. Returns
    its id and everyone's keys."""
    most: int = tracker.GAMES[kind].MAX_PLAYERS
    people = min(people, most)
    bots = min(bots, most - people)
    new = {"op": "create", "kind": kind, "name": "P0", "bots": bots, "money": True}
    created = ok(new | {"account": account(0)} | settings)
    game, keys = created["game"], [created["key"]]
    for index in range(1, people):
        join = {"op": "join", "game": game, "code": created["view"]["join"]}
        keys.append(ok(join | {"name": f"P{index}", "account": account(index)})["key"])
    ok({"op": "start", "game": game, "key": keys[0]})
    return game, keys


def check_accounts(store: SqliteStore) -> None:
    """Everyone's balance is what the history says, and nobody is below zero."""
    assert accounts.problems(store) == []
    assert all(person["balance"] >= 0 for person in store.everyone())


def any_move(view: dict[str, Any], rng: random.Random) -> dict[str, Any]:
    kind, phase = view["kind"], view["phase"]
    if kind == "stopbus":
        if phase == "draw":
            return {"type": "draw", "source": "deck"}
        if phase == "discard":
            return {"type": "discard", "card": rng.choice(view["hand"])}
        return {"type": "stop", "stop": rng.random() < 0.5}
    if phase == "trumps":
        return {"type": "trumps", "suit": rng.choice("SHDC")}
    if phase == "bid":
        bids = [bid for bid in range(view["hand_size"] + 1) if bid != view["blocked_bid"]]
        return {"type": "bid", "bid": rng.choice(bids)}
    if kind == "sevens" and view["can_knock"]:
        return {"type": "knock"}
    if view.get("can_hold") and rng.random() < 0.5:
        return {"type": "hold"}
    return (
        {"type": "play", "card": rng.choice(view["legal"])} if view["legal"] else {"type": "play"}
    )


def play(game: str, keys: list[str], rng: random.Random) -> list[dict[str, Any]]:
    """Play a game to the end with random moves. Checks the pot after every one of them, and
    returns everyone's last answer."""
    paid: list[int] = [0] * len(keys)
    for _ in range(4000):
        answers = [ok({"op": "state", "game": game, "key": key}) for key in keys]
        view = answers[0]["view"]
        if view["phase"] == "game_over":
            return answers

        books = [answer["money"] for answer in answers]
        now = [money.total(book["paid"]) for book in books]
        assert all(after >= before for before, after in zip(paid, now, strict=True))
        assert len({book["pot"] for book in books}) == 1
        assert books[0]["pot"] >= sum(now)
        if not books[0]["agents"]:
            assert books[0]["pot"] == sum(now)
        paid = now

        turn = view["current"] if view["kind"] == "stopbus" else view["turn"]
        mover = next((i for i, a in enumerate(answers) if a["view"]["you"] == turn), None)
        if view["phase"] in ("round_over", "hand_over", "scores"):
            step = {name: view[name] for name in ("round_number", "hand_number") if name in view}
            ok({"op": "next", "game": game, "key": keys[0], "phase": view["phase"]} | step)
        elif mover is not None:
            action = any_move(answers[mover]["view"], rng)
            request = {"op": "act", "game": game, "key": keys[mover], "action": action}
            ok(request | {"version": answers[mover]["view"]["version"]})
    raise AssertionError("The game never finished")


@pytest.mark.parametrize("agents_pay", [False, True])
@pytest.mark.parametrize(("people", "bots"), [(3, 0), (2, 2), (1, 3)])
@pytest.mark.parametrize("kind", KINDS)
def test_every_penny_paid_is_paid_out(
    kind: str, people: int, bots: int, agents_pay: bool, store: SqliteStore
) -> None:
    rng = random.Random(f"{kind}{people}{bots}{agents_pay}")
    random.seed(rng.random())
    for _ in range(4):
        game, keys = table(kind, people, bots, agents_pay=agents_pay)
        answers = play(game, keys, rng)
        results = [answer["money"]["past"][-1] for answer in answers]
        doc = store.get(game)
        assert doc is not None
        check_accounts(store)
        for index, result in enumerate(results):
            played = accounts.rebuild(store.history(account(index)))[account(index)]["games"][-1]
            assert played["ended"] and played["id"] == game
            assert (played["cost"], played["won"]) == (money.total(result["paid"]), result["won"])

        put_in = [money.total(result["paid"]) for result in results]
        taken = [result["won"] for result in results]
        pot = results[0]["pot"]
        agents_put_in = pot - sum(put_in)
        assert agents_put_in >= 0 and (agents_pay and bots) or agents_put_in == 0

        seats = [answer["view"]["you"] for answer in answers]
        winners = money.winners(doc)
        if results[0]["refunded"]:
            assert taken == put_in
            assert not any(money.plays_for_money(doc, seat) for seat in winners)
        else:
            share = pot // len(results[0]["winners"])
            assert taken == [share if seat in winners else 0 for seat in seats]
            # Whatever people don't take, the bank keeps: an agent's share, or odd pennies
            if all(seat in seats for seat in winners):
                assert pot - sum(taken) < len(winners)


def test_what_each_game_costs() -> None:
    usual = {kind: {"money": {"prices": prices}} for kind, prices in money.PRICES.items()}
    doc: dict[str, Any] = {"kind": "sevens", "knocks": [0, 3]} | usual["sevens"]
    assert money.costs(doc, 0) == [("start", 1, 10)]
    assert money.costs(doc, 1) == [("start", 1, 10), ("knock", 3, 15)]

    doc = {"kind": "stopbus", "starting_lives": 5} | usual["stopbus"]
    assert money.costs(doc, 0) == [("life", 5, 100)]

    rounds = [{"bids": [2, 0], "won": [0, 0]}, {"bids": [1, 3], "won": [1, 0]}]
    doc = {"kind": "blob", "rounds": rounds, "seats": [{}, {}]} | usual["blob"]
    assert money.costs(doc, 0) == [("start", 1, 20), ("blob", 2, 10)]
    assert money.costs(doc, 1) == [("start", 1, 20), ("blob", 3, 15)]


def test_trumps_is_free_on_a_dogs_chance() -> None:
    doc = trumps.new_game({"name": "P0", "bots": 0})
    money.set_up(doc, {"money": True})
    doc["seats"] = [{"name": f"P{seat}", "kind": "human"} for seat in range(4)]
    doc["hands_in"] = [1, 1, 1, 1]
    doc["status"] = [trumps.IN, trumps.DOG, trumps.BLIND, trumps.OUT]
    doc["chooser"] = 0
    trumps.deal_hand(doc, 5)

    assert [money.total(money.costs(doc, seat)) for seat in range(4)] == [20, 10, 10, 10]


def test_looking_for_the_first_card_in_sevens_is_free(monkeypatch: pytest.MonkeyPatch) -> None:
    import sevens

    pack = [card for card in sevens.full_pack() if card != "7D"]
    monkeypatch.setattr(sevens, "deal", lambda players: ([[], [], []], [*pack[:3], "7D", "AS"]))
    game, keys = table("sevens", 3, 0)
    for _ in range(2):
        answers = [ok({"op": "state", "game": game, "key": key}) for key in keys]
        mover = next(i for i, a in enumerate(answers) if a["view"]["you"] == a["view"]["turn"])
        version = answers[mover]["view"]["version"]
        request = {"op": "act", "game": game, "key": keys[mover], "version": version}
        ok(request | {"action": {"type": "knock"}})

    assert ok({"op": "state", "game": game, "key": keys[0]})["money"]["pot"] == 30


def finished(kind: str, kinds: list[str], agents: bool, **result: Any) -> dict[str, Any]:
    """A game that has just ended, with everyone's seats and the parts of it that cost money."""
    seats = [{"name": f"S{seat}", "kind": kind} for seat, kind in enumerate(kinds)]
    people = [{"seat": seat} for seat, kind in enumerate(kinds) if kind == "human"]
    book = {"agents": agents, "past": [], "moved": 0, "closed": False}
    book["prices"] = money.PRICES[kind]
    ended = {"phase": "game_over", "games_played": 1, "money": book}
    return {"kind": kind, "seats": seats, "people": people} | ended | result


def test_a_tie_shares_the_pot_and_the_bank_keeps_odd_pennies() -> None:
    rounds = [{"bids": [0, 0, 1], "won": [0, 0, 0]}]
    doc = finished("blob", ["human"] * 3, False, rounds=rounds, winners=[0, 1])
    money.settle(doc)

    [result] = doc["money"]["past"]
    assert result["pot"] == 65 and result["winners"] == [0, 1]
    assert [person["won"] for person in result["people"]] == [32, 32, 0]


@pytest.mark.parametrize(("agents", "won"), [(False, [40, 0]), (True, [30, 0])])
def test_a_tie_with_an_agent(agents: bool, won: list[int]) -> None:
    kinds = ["human", "human", "bot"]
    rounds = [{"bids": [0] * 3, "won": [0] * 3}]
    doc = finished("blob", kinds, agents, rounds=rounds, winners=[0, 2])
    money.settle(doc)

    assert [person["won"] for person in doc["money"]["past"][0]["people"]] == won


@pytest.mark.parametrize(
    ("lives", "winner", "agents", "refunded"),
    [
        ([0, 2, 1], None, False, True),  # Only agents left, and they were not paying
        ([0, 2, 1], None, True, False),  # Only agents left, so the bank keeps the pot
        ([0, 0, 0], None, True, True),  # Nobody left
        ([0, 3, 0], 1, True, False),
    ],
)
def test_stop_the_bus_without_a_person_winning(
    lives: list[int], winner: int | None, agents: bool, refunded: bool
) -> None:
    kinds, game = ["human", "bot", "bot"], {"lives": lives}
    doc = finished("stopbus", kinds, agents, starting_lives=5, winner=winner, game=game)
    money.settle(doc)

    [result] = doc["money"]["past"]
    assert result["refunded"] is refunded
    assert result["people"] == [{"paid": [("life", 5, 100)], "won": 100 if refunded else 0}]


def test_games_without_money_say_nothing_about_it() -> None:
    created = ok({"op": "create", "kind": "sevens", "name": "Ann", "bots": 2})
    assert "money" not in created
    started = ok({"op": "start", "game": created["game"], "key": created["key"]})
    assert "money" not in started


def test_a_game_for_money_needs_accounts() -> None:
    new = {"op": "create", "kind": "sevens", "name": "Ann", "bots": 0, "money": True}
    for bad in (None, "", "short", "account-99", "<script>alert(1)", 12345678):
        status, answer = call(new | {"account": bad})
        assert status == 400 and "log in" in answer["error"]
    for bad_choice in ({"money": "yes"}, {"agents_pay": 1}):
        assert call(new | {"account": account(0)} | bad_choice)[0] == 400

    created = ok(new | {"account": account(0)})
    assert created["money"]["account"] == account(0) and created["money"]["pot"] == 0
    join = {"op": "join", "game": created["game"], "code": created["view"]["join"], "name": "Ben"}
    assert "log in" in call(join)[1]["error"]
    assert "already in this game" in call(join | {"account": account(0)})[1]["error"]
    joined = ok(join | {"account": account(1)})
    assert joined["money"]["account"] == account(1)
    # Only the list of who can still be invited, in the waiting room, goes by account
    assert joined.pop("invites") == {account(0): "here", account(1): "here"}
    assert account(0) not in json.dumps(joined)
    # Whatever the phone says, they play under the account's own name
    assert joined["view"]["people"] == ["P0", "P1"]


def test_the_host_chooses_the_prices() -> None:
    game, keys = table("sevens", 2, 0, prices={"start": 25, "knock": 100})
    book = ok({"op": "state", "game": game, "key": keys[1]})["money"]
    assert book["prices"] == {"start": 25, "knock": 100} and book["pot"] == 50
    game, keys = table("stopbus", 2, 0, lives=3, prices={"life": 5})
    assert ok({"op": "state", "game": game, "key": keys[0]})["money"]["pot"] == 30
    game, keys = table("blob", 3, 0, prices={"blob": 15})
    book = ok({"op": "state", "game": game, "key": keys[0]})["money"]
    assert book["prices"] == {"start": 20, "blob": 15}

    new = {"op": "create", "kind": "sevens", "bots": 2, "money": True, "account": account(0)}
    for bad in ({"life": 5}, {"knock": 0}, {"knock": 7}, {"knock": 105}, {"knock": "5"}, [5]):
        assert call(new | {"prices": bad})[0] == 400, bad
    assert call(new | {"prices": {"knock": True}})[0] == 400


@pytest.mark.parametrize("kind", KINDS)
def test_the_new_game_screen_offers_the_same_prices(kind: str) -> None:
    import re

    script = Path(tracker.__file__).with_name("room.js").read_text(encoding="utf-8")
    offered = re.search(rf"^  {kind}: \[(\[\".*)\],$", script, re.MULTILINE)
    assert offered is not None
    prices = re.findall(r'\["(\w+)", "[^"]+", (\d+)\]', offered[1])
    assert {what: int(price) for what, price in prices} == money.PRICES[kind]
    step = re.search(r"PRICE_STEP = (\d+), HIGHEST_PRICE = (\d+)", script)
    assert step is not None
    assert [int(n) for n in step.groups()] == [money.PRICE_STEP, money.HIGHEST_PRICE]


@pytest.mark.parametrize("kind", KINDS)
def test_the_host_can_end_a_game_and_everyone_gets_their_money_back(
    kind: str, store: SqliteStore
) -> None:
    game, keys = table(kind, 3, 1)
    paid = [ok({"op": "state", "game": game, "key": key})["money"]["paid"] for key in keys]
    status, answer = call({"op": "end", "game": game, "key": keys[1]})
    assert status == 400 and "Only the host" in answer["error"]
    assert not ok({"op": "state", "game": game, "key": keys[1]})["can_end"]

    ended = ok({"op": "end", "game": game, "key": keys[0]})
    assert ended["ended"] and not ended["can_end"]
    for key, was in zip(keys, paid, strict=True):
        after = ok({"op": "state", "game": game, "key": key})
        assert after["ended"] and after["money"]["closed"] and after["money"]["pot"] == 0
        [result] = after["money"]["past"]
        assert result["refunded"] and result["paid"] == was
        assert result["won"] == money.total(was)
        assert after["money"]["you"]["balance"] == accounts.LOAN
    check_accounts(store)

    # Nothing else can happen in it. Whoever tries is shown that it has ended
    version = ok({"op": "state", "game": game, "key": keys[0]})["view"]["version"]
    for body in (
        {"op": "act", "version": version, "action": {"type": "knock"}},
        {"op": "next"},
        {"op": "again", "games_played": 0},
        {"op": "start"},
        {"op": "end"},
    ):
        after = ok(body | {"game": game, "key": keys[0]})
        assert after["ended"] and len(after["money"]["past"]) == 1
        assert after["view"]["version"] == version


@pytest.mark.parametrize("kind", KINDS)
def test_a_game_without_money_can_be_ended_too(kind: str) -> None:
    bots: int = min(3, tracker.GAMES[kind].MAX_PLAYERS - 1)
    made = ok({"op": "create", "kind": kind, "name": "Ann", "bots": bots})
    host = {"game": made["game"], "key": made["key"]}
    assert made["can_end"] and not made["ended"]
    ok(host | {"op": "start"})
    ended = ok(host | {"op": "end"})
    assert ended["ended"] and "agent_in" not in ended and "money" not in ended


def test_a_waiting_room_can_be_ended() -> None:
    new = {"op": "create", "kind": "sevens", "name": "Ann", "bots": 1, "money": True}
    made = ok(new | {"account": account(0)})
    host = {"game": made["game"], "key": made["key"]}
    ended = ok(host | {"op": "end"})
    assert ended["ended"] and ended["money"]["past"] == []
    join = {"op": "join", "game": made["game"], "code": made["view"]["join"], "name": "Ben"}
    assert "has been ended" in call(join | {"account": account(1)})[1]["error"]
    assert ok(host | {"op": "start"})["view"]["phase"] == "lobby"


@pytest.mark.parametrize("kind", KINDS)
def test_ending_a_finished_game_does_not_change_who_won_what(kind: str, store: SqliteStore) -> None:
    game, keys = table(kind, 3 if kind == "blob" else 2, 0)
    last = play(game, keys, random.Random(5))
    assert last[0]["can_end"] and not last[1]["can_end"]
    paid_out = [ok({"op": "state", "game": game, "key": key})["money"] for key in keys]
    assert len(paid_out[0]["past"]) == 1 and not paid_out[0]["past"][0]["refunded"]
    ended = ok({"op": "end", "game": game, "key": keys[0]})
    assert ended["ended"] and not ended["can_end"] and ended["view"]["phase"] == "game_over"
    again = {"op": "again", "game": game, "key": keys[1], "games_played": 1}
    assert ok(again)["view"]["phase"] == "game_over", "it can't be played again"
    assert [ok({"op": "state", "game": game, "key": key})["money"] for key in keys] == paid_out
    check_accounts(store)


def test_a_result_missed_by_a_closed_phone_can_still_be_found() -> None:
    rng = random.Random(3)
    game, keys = table("sevens", 2, 0)
    first = play(game, keys, rng)
    ok({"op": "again", "game": game, "key": keys[0], "games_played": 1})
    later = ok({"op": "state", "game": game, "key": keys[1]})

    assert later["money"]["game"] == 2 and later["money"]["pot"] >= 20
    assert later["money"]["past"] == first[1]["money"]["past"]
    play(game, keys, rng)
    last = ok({"op": "state", "game": game, "key": keys[1]})["money"]
    assert [result["game"] for result in last["past"]] == [1, 2]


@pytest.mark.parametrize("kind", KINDS)
def test_an_abandoned_game_gives_the_money_back(kind: str, clock: Clock) -> None:
    game, keys = table(kind, 3, 0)
    look = {"op": "state", "game": game, "key": keys[1]}
    before = ok(look)["money"]

    clock.now += DAY - 60
    assert not ok(look)["money"]["closed"]
    clock.now += 120
    after = ok(look)
    assert after["money"]["closed"] and after["money"]["pot"] == 0
    [result] = after["money"]["past"]
    assert result["refunded"] and result["won"] == money.total(before["paid"])

    # It stays closed, and nobody is paid twice
    act = {"op": "act", "game": game, "key": keys[1], "version": after["view"]["version"]}
    assert "closed" in call(act | {"action": {}})[1]["error"]
    clock.now += 5 * DAY
    assert ok(look)["money"]["past"] == [result]


def test_a_game_without_money_never_closes(clock: Clock) -> None:
    created = ok({"op": "create", "kind": "blob", "name": "Ann", "bots": 2})
    ok({"op": "start", "game": created["game"], "key": created["key"]})
    clock.now += 5 * DAY
    assert ok({"op": "state", "game": created["game"], "key": created["key"]})["view"]


def test_avatars_reach_everyone_in_the_game() -> None:
    look = {"hair": "bob", "skin": "#f1c7a5"}
    new = {"op": "create", "kind": "sevens", "name": "Ann", "bots": 1, "look": look}
    created = ok(new)
    assert created["looks"] == [look]
    joined = ok({"op": "join", "game": created["game"], "code": created["view"]["join"]})
    assert joined["looks"] == [look, None]

    started = ok({"op": "start", "game": created["game"], "key": created["key"]})
    kinds = [seat["kind"] for seat in started["view"]["seats"]]
    assert started["looks"][started["view"]["you"]] == look
    assert [found for found in started["looks"] if found] == [look] and "bot" in kinds


@pytest.mark.parametrize(
    "look",
    [
        "bob",
        {"hair": 1},
        {"skin": "red;}"},
        {"hair": '"><script>'},
        {"hair": "x" * 40},
        {f"part{n}": "a" for n in range(31)},
    ],
)
def test_avatars_that_make_no_sense_are_dropped(look: object) -> None:
    assert rooms.clean_look(look) is None


def test_blob_counts_are_the_ones_on_the_scoreboard() -> None:
    game, keys = table("blob", 3, 0)
    answers = play(game, keys, random.Random(5))
    totals = [
        sum(blob.blobs(hand)[answer["view"]["you"]] for hand in answer["view"]["rounds"])
        for answer in answers
    ]
    paid = [
        {what: count for what, count, _ in answer["money"]["past"][0]["paid"]} for answer in answers
    ]
    assert [cost.get("blob", 0) for cost in paid] == totals
