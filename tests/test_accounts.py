import json
import os
import random
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

os.environ["TRACKER_TOKEN"] = "test-token"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tracker"))

import accounts  # noqa: E402
import handler as tracker  # noqa: E402
import money  # noqa: E402
import rooms  # noqa: E402
import upkeep  # noqa: E402
from rooms import GameError  # noqa: E402
from store import DynamoStore, SqliteStore  # noqa: E402

LOOK: dict[str, str] = {"hair": "bob", "skin": "#f1c7a5"}


@pytest.fixture(autouse=True)
def store(monkeypatch: pytest.MonkeyPatch) -> SqliteStore:
    fresh = SqliteStore()
    monkeypatch.setattr(tracker, "STORE", fresh)
    monkeypatch.setattr(rooms, "AGENT_TURN_SECONDS", 0)
    return fresh


def call(body: object, api: str = "account") -> tuple[int, dict[str, Any]]:
    event = {
        "requestContext": {"http": {"method": "POST"}},
        "rawPath": f"/test-token/api/{api}",
        "body": json.dumps(body),
    }
    response = tracker.handler(event)
    return response["statusCode"], json.loads(response["body"])


def ok(body: dict[str, Any], api: str = "account") -> dict[str, Any]:
    status, response = call(body, api)
    assert status == 200, response
    return response


def refused(body: object, api: str = "account") -> str:
    status, response = call(body, api)
    assert status == 400, response
    return response["error"]


def new(name: str) -> str:
    return ok({"op": "create", "name": name, "look": LOOK})["person"]["id"]


def balance(who: str) -> int:
    return ok({"op": "standing", "me": who})["person"]["balance"]


def sevens(*people: str, **settings: Any) -> tuple[str, list[str]]:
    """A game of Sevens for money that has started. Returns its id and everyone's keys."""
    return started("sevens", *people, **settings)


def started(kind: str, *people: str, **settings: Any) -> tuple[str, list[str]]:
    create = {"op": "create", "kind": kind, "bots": 0, "money": True, "account": people[0]}
    made = ok(create | settings, "game")
    keys = [made["key"]]
    for who in people[1:]:
        join = {"op": "join", "game": made["game"], "code": made["view"]["join"], "account": who}
        keys.append(ok(join, "game")["key"])
    ok({"op": "start", "game": made["game"], "key": keys[0]}, "game")
    return made["game"], keys


def play_sevens(game: str, keys: list[str], rng: random.Random, moves: int = 1000) -> None:
    for _ in range(moves):
        for key in keys:
            view = ok({"op": "state", "game": game, "key": key}, "game")["view"]
            if view["phase"] == "game_over":
                return
            if view["turn"] == view["you"]:
                move = {"type": "play", "card": rng.choice(view["legal"])} if view["legal"] else {}
                act = {"op": "act", "game": game, "key": key, "version": view["version"]}
                ok(act | {"action": move or {"type": "knock"}}, "game")


# --- accounts ---


def test_a_new_account_starts_with_a_loan() -> None:
    made = ok({"op": "create", "name": "  Ann   Lee ", "look": LOOK})["person"]
    assert made["name"] == "Ann Lee" and made["look"] == LOOK
    assert (made["balance"], made["owed"], made["overall"]) == (500, 500, 0)

    person = ok({"op": "person", "me": made["id"], "who": made["id"]})["person"]
    [loan] = person["loans"]
    assert (loan["why"], loan["amount"], loan["owed"]) == ("start", 500, 500)
    assert person["games"] == []


def test_an_account_can_be_used_from_any_phone() -> None:
    ann, ben = new("Ann"), new("ben")
    people = ok({"op": "everyone", "me": None})
    assert [person["name"] for person in people["people"]] == ["Ann", "ben"]
    assert people["problems"] == []
    assert ok({"op": "standing", "me": ann})["person"]["id"] == ann
    # Other people's loans can be seen, but not their games
    assert "games" not in ok({"op": "person", "me": ann, "who": ben})["person"]


def test_no_two_accounts_have_the_same_name() -> None:
    ann, ben = new("Ann"), new("Ben")
    assert "already an account called ANN" in refused({"op": "create", "name": "ANN", "look": LOOK})
    assert "already an account" in refused({"op": "rename", "me": ben, "name": " ann "})
    assert ok({"op": "rename", "me": ann, "name": "ANN"})["person"]["name"] == "ANN"
    assert ok({"op": "rename", "me": ben, "name": "Benny"})["person"]["name"] == "Benny"
    new("Ben")  # Nobody has it any more
    assert len(ok({"op": "everyone"})["people"]) == 3


def test_requests_that_make_no_sense_change_nothing(store: SqliteStore) -> None:
    ann = new("Ann")
    before = store.history()
    for body in (
        [],
        {},
        {"op": "nonsense", "me": ann},
        {"op": "create", "name": " ", "look": LOOK},
        {"op": "create", "name": 5, "look": LOOK},
        {"op": "create", "name": "Ben", "look": {"hair": "<script>"}},
        {"op": "create", "name": "Ben"},
        {"op": "rename", "me": ann, "name": ""},
        {"op": "rename", "me": "nobody", "name": "Ben"},
        {"op": "look", "me": ann, "look": None},
        {"op": "standing", "me": ["a"]},
        {"op": "person", "me": ann, "who": None},
        {"op": "repay", "me": ann, "amount": 0},
        {"op": "repay", "me": ann, "amount": -5},
        {"op": "repay", "me": ann, "amount": True},
        {"op": "repay", "me": ann, "amount": 501},
    ):
        refused(body)
    ok({"op": "rename", "me": ann, "name": "Ann"})  # Not a change
    assert store.history() == before and len(store.everyone()) == 1


def test_repaying_the_bank() -> None:
    ann = new("Ann")
    after = ok({"op": "repay", "me": ann, "amount": 200})["person"]
    assert (after["balance"], after["owed"], after["overall"]) == (300, 300, 0)
    assert "repay that much" in refused({"op": "repay", "me": ann, "amount": 301})


def test_the_bank_lends_more_when_someone_runs_out(store: SqliteStore) -> None:
    ann, ben = new("Ann"), new("Ben")
    ok({"op": "repay", "me": ann, "amount": 480})
    game, _ = started("stopbus", ann, ben, lives=9, prices={"life": 100})

    person = ok({"op": "person", "me": ann, "who": ann})["person"]
    assert [loan["why"] for loan in person["loans"]] == ["start", "repay", "more", "more"]
    assert person["balance"] == 20 + 1000 - 900 and person["owed"] == 1020
    assert balance(ben) == 100
    extra = [e for e in store.history(ann) if e["t"] == "loan" and e["why"] == "more"]
    assert all(entry["game"] == game and entry["kind"] == "stopbus" for entry in extra)
    assert accounts.problems(store) == []


# --- playing for money ---


def test_a_move_and_what_it_costs_are_saved_together(
    store: SqliteStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    ann, ben = new("Ann"), new("Ben")
    game, keys = sevens(ann, ben)
    assert balance(ann) == balance(ben) == 490
    before, history = store.get(game), store.history()
    assert before is not None

    after = json.loads(json.dumps(before)) | {"version": before["version"] + 1}
    after["knocks"][0] += 1
    seat_0 = next(info["account"] for info in before["people"] if info["seat"] == 0)
    cost = money.entries(before, after)
    assert [(entry["who"], entry["what"], entry["amount"]) for entry in cost] == [
        (seat_0, "knock", 5)
    ]

    # If the history can't be saved, neither is the move
    with pytest.raises(GameError):
        store.update(after, before["version"], [*cost, cost[0] | {"who": "nobody"}])
    assert store.get(game) == before and store.history() == history

    # The same move arriving twice is only paid for once
    assert store.update(after, before["version"], cost)
    assert not store.update(after, before["version"], cost)
    assert balance(seat_0) == 485 and len(store.history()) == len(history) + 1


def test_looking_again_costs_nothing(store: SqliteStore) -> None:
    ann, ben = new("Ann"), new("Ben")
    game, keys = sevens(ann, ben)
    history = store.history()
    for _ in range(3):
        for key in keys:
            ok({"op": "state", "game": game, "key": key}, "game")
        ok({"op": "start", "game": game, "key": keys[0]}, "game")
    assert store.history() == history


def test_every_game_adds_up_and_can_be_rebuilt(store: SqliteStore) -> None:
    people = [new(name) for name in ("Ann", "Ben", "Cat")]
    rng = random.Random(8)
    game, keys = sevens(*people)
    for played in range(1, 6):
        play_sevens(game, keys, rng)
        assert sum(balance(who) for who in people) == 1500
        ok({"op": "again", "game": game, "key": keys[1], "games_played": played}, "game")
        assert sum(balance(who) for who in people) == 1470, "the new pot has 10p from each"

    rebuilt = accounts.rebuild(store.history())
    for person in store.everyone():
        assert accounts.standing(rebuilt[person["id"]]) == person
        games = rebuilt[person["id"]]["games"]
        assert [(g["n"], g["ended"]) for g in games] == [(n, n < 6) for n in range(1, 7)]
        assert person["overall"] == sum(g["won"] - g["cost"] for g in games)


def test_a_finished_game_says_who_played_and_how_they_did(store: SqliteStore) -> None:
    ann, ben, cat = new("Ann"), new("Ben"), new("Cat")
    game, keys = sevens(ann, ben, cat, bots=2, agents_pay=True, prices={"start": 100})
    play_sevens(game, keys, random.Random(2))
    ok({"op": "rename", "me": ben, "name": "Benny"})

    def games(who: str) -> list[dict[str, Any]]:
        return ok({"op": "person", "me": who, "who": who})["person"]["games"]

    [hers], [his] = games(ann), games(ben)
    assert [player["name"] for player in hers["players"]] == ["Benny", "Cat"]
    assert [player["name"] for player in his["players"]] == ["Ann", "Cat"]
    assert hers["players"][0]["change"] == his["won"] - his["cost"]
    assert hers["agents"] == 2 and hers["agents_paid"] >= 200 and hers["pot"] == his["pot"]
    assert accounts.problems(store) == []


@pytest.mark.parametrize(
    "change", [{"won": 5000}, {"pot": 5000}, {"refunded": True}, {"agents_paid": 5}, {"agents": 1}]
)
def test_the_daily_check_compares_players_records_of_a_game(
    change: dict[str, Any], store: SqliteStore
) -> None:
    ann, ben = new("Ann"), new("Ben")
    game, keys = sevens(ann, ben)
    play_sevens(game, keys, random.Random(6))
    assert accounts.problems(store) == []

    number, saved = store.db.execute(
        "SELECT number, entry FROM history WHERE entry ->> 't' = 'ended' AND who = ?", (ann,)
    ).fetchone()
    wrong = json.dumps(json.loads(saved) | change)
    store.db.execute("UPDATE history SET entry = ? WHERE number = ?", (wrong, number))
    assert any("does not add up" in problem for problem in accounts.problems(store))


def test_nobody_can_count_blobs_from_the_balances(store: SqliteStore) -> None:
    ann, ben, cat, dan = (new(name) for name in ("Ann", "Ben", "Cat", "Dan"))
    ok({"op": "repay", "me": ben, "amount": 495})
    game, keys = started("blob", ann, ben, cat)
    doc = store.get(game)
    assert doc is not None

    def seen(by: str | None) -> dict[str, int]:
        found = ok({"op": "everyone", "me": by})["people"]
        return {person["name"]: person["balance"] for person in found}

    before = {"Ann": 500, "Ben": 5, "Cat": 500, "Dan": 500}
    assert seen(dan) == seen(None) == before
    assert seen(ann) == before | {"Ann": 480}
    assert balance(ben) == 485, "the bank lent £5"
    # The loan would show it too
    loans = ok({"op": "person", "me": ann, "who": ben})["person"]
    assert loans["balance"] == 5 and [loan["why"] for loan in loans["loans"]] == ["start", "repay"]
    mine = ok({"op": "person", "me": ben, "who": ben})["person"]
    assert mine["balance"] == 485 and len(mine["loans"]) == 3 and len(mine["games"]) == 1

    ok({"op": "end", "game": game, "key": keys[0]}, "game")
    assert seen(dan) == before | {"Ben": 505}


def test_a_site_without_a_database_has_no_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    def script() -> str:
        event = {
            "requestContext": {"http": {"method": "GET"}},
            "rawPath": "/test-token/assets/accounts.js",
        }
        return tracker.handler(event)["body"]

    assert "const KEEPS_ACCOUNTS = true;" in script()
    monkeypatch.setattr(tracker, "STORE", DynamoStore("games", client=object()))
    assert "const KEEPS_ACCOUNTS = false;" in script()
    assert "does not keep accounts" in refused({"op": "everyone"})
    create = {"op": "create", "kind": "sevens", "bots": 2, "money": True, "account": "account-0"}
    assert "does not keep accounts" in refused(create, "game")


# --- accounts that a phone kept for itself ---


def phone(who: str, name: str, **more: Any) -> list[dict[str, Any]]:
    """What a phone's own history looks like: one finished game, and one still being played."""
    about, game = {"who": who, "at": 1_800_000_000_000}, {"game": "aB_-12345678", "kind": "sevens"}
    return [
        about | {"t": "account", "name": "First name"},
        about | {"t": "look", "look": LOOK},
        about | {"t": "loan", "amount": 500, "why": "start"},
        about | {"t": "name", "name": name},
        about | game | {"t": "paid", "n": 1, "what": "start", "count": 1, "amount": 10},
        about | game | {"t": "paid", "n": 1, "what": "knock", "count": 2, "amount": 10},
        about | game | {"t": "ended", "n": 1, "won": 45, "pot": 45, "refunded": False},
        about | game | {"t": "loan", "amount": 500, "why": "more"},
        about | game | {"t": "paid", "n": 2, "what": "start", "count": 1, "amount": 10},
        about | {"t": "repay", "amount": 100},
    ]


def test_accounts_are_copied_from_a_phone_once(store: SqliteStore) -> None:
    ann = "0123456789abcdef01234567"
    stray = {"t": "repay", "who": "someone-else", "amount": 5, "at": 1}
    sent = {"op": "copy", "history": [stray, *phone(ann, "Ann")]}
    assert ok(sent) == {"copied": 1, "renamed": []}
    person = ok({"op": "person", "me": ann, "who": ann})["person"]
    assert (person["name"], person["look"]) == ("Ann", LOOK)
    # The game that was still being played was on a server that has gone
    assert (person["balance"], person["owed"], person["overall"]) == (925, 900, 25)
    assert [(g["cost"], g["won"], g["refunded"]) for g in person["games"]] == [
        (20, 45, False),
        (10, 10, True),
    ]
    assert accounts.problems(store) == []

    history = store.history()
    assert ok(sent) == {"copied": 0, "renamed": []}
    assert store.history() == history


def test_a_copied_name_that_is_taken_gets_a_number(store: SqliteStore) -> None:
    new("Bartholomew XV")
    ids = ["phone-one-0001", "phone-two-0002"]
    first = ok({"op": "copy", "history": phone(ids[0], "bartholomew xv")})
    assert first["renamed"] == [{"was": "bartholomew xv", "now": "bartholomew 2"}]
    second = ok({"op": "copy", "history": phone(ids[1], "Bartholomew XV")})
    assert second["renamed"] == [{"was": "Bartholomew XV", "now": "Bartholomew 3"}]
    assert accounts.problems(store) == []


@pytest.mark.parametrize(
    "change",
    [
        {"t": "gift"},
        {"amount": "500"},
        {"amount": -500},
        {"amount": True},
        {"amount": 10**12},
        {"why": "<b>"},
        {"who": "x"},
        {"at": None},
        {"kind": "poker"},
        {"kind": ["sevens"]},
    ],
)
def test_a_phone_history_that_makes_no_sense_is_refused(
    change: dict[str, Any], store: SqliteStore
) -> None:
    history = phone("0123456789abcdef", "Ann")
    history[2] |= change
    assert "can’t be read" in refused({"op": "copy", "history": history})
    assert store.everyone() == []


def test_a_phone_history_must_be_a_list_of_entries() -> None:
    twice = phone("0123456789abcdef", "Ann")[:1] * 2
    for bad in (None, {}, "[]", [None], [[]], twice, phone("0123456789abcdef", "Ann")[:1] + [5]):
        assert "can’t be read" in refused({"op": "copy", "history": bad})


# --- looking after the database ---


def test_everything_survives_a_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "games.db"
    monkeypatch.setattr(tracker, "STORE", SqliteStore(file))
    ann, ben = new("Ann"), new("Ben")
    game, keys = sevens(ann, ben)
    rng = random.Random(4)
    play_sevens(game, keys, rng, moves=3)
    seen = [ok({"op": "state", "game": game, "key": key}, "game") for key in keys]
    tracker.STORE.db.close()

    monkeypatch.setattr(tracker, "STORE", SqliteStore(file))
    assert [ok({"op": "state", "game": game, "key": key}, "game") for key in keys] == seen
    play_sevens(game, keys, rng)
    assert balance(ann) + balance(ben) == 1000
    tracker.STORE.db.close()


def test_the_daily_check_reports_a_balance_that_is_wrong(store: SqliteStore) -> None:
    ann = new("Ann")
    new("Ben")
    upkeep.check()
    assert ok({"op": "everyone"})["problems"] == []
    store.db.execute("UPDATE accounts SET balance = 9999 WHERE id = ?", (ann,))
    upkeep.check()
    problems = ok({"op": "everyone"})["problems"]
    assert any("Ann: balance is 9999, but the history says 500" in text for text in problems)
    assert not any("Ben" in text for text in problems)
    store.db.execute("DELETE FROM accounts WHERE id = ?", (ann,))
    upkeep.check()
    assert ok({"op": "everyone"})["problems"] == [
        f"Account {ann} is missing from the list of accounts"
    ]
    tracker.PROBLEMS.clear()


def test_money_comes_back_from_games_nobody_opens_again(
    store: SqliteStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    ann, ben = new("Ann"), new("Ben")
    game, keys = sevens(ann, ben)
    upkeep.tidy()
    assert balance(ann) == 490
    clock = [money.time.time() + money.ABANDONED_AFTER_SECONDS + 60]
    monkeypatch.setattr(money.time, "time", lambda: clock[0])
    upkeep.tidy()
    upkeep.tidy()
    assert balance(ann) == balance(ben) == 500
    assert ok({"op": "state", "game": game, "key": keys[0]}, "game")["money"]["closed"]

    clock[0] += rooms.GAME_LIFETIME_SECONDS
    upkeep.tidy()
    assert store.get(game) is None
    assert accounts.problems(store) == [] and balance(ann) == 500


def test_a_game_still_going_when_it_expires_gives_its_money_back(
    store: SqliteStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    ann, ben = new("Ann"), new("Ben")
    game, _ = sevens(ann, ben)
    doc = store.get(game)
    assert doc is not None
    late = doc["expires"] + 1
    assert store.update(doc | {"money": doc["money"] | {"moved": late}}, doc["version"])
    monkeypatch.setattr(money.time, "time", lambda: late)
    upkeep.tidy()
    assert store.get(game) is None and balance(ann) == balance(ben) == 500


def test_backups_are_whole_and_old_ones_go(tmp_path: Path, store: SqliteStore) -> None:
    new("Ann")
    (tmp_path / "notes.txt").write_text("mine")
    today = date(2026, 12, 25)
    for days in range(40):
        upkeep.back_up(tmp_path, today + timedelta(days=days))
    copies = sorted(tmp_path.glob("*.db"))
    assert len(copies) == upkeep.BACKUPS_KEPT and copies[-1].name == "games-2027-02-02.db"
    assert (tmp_path / "notes.txt").exists() and not list(tmp_path.glob("*.part"))

    saved = SqliteStore(copies[-1])
    assert saved.everyone() == store.everyone() and saved.history() == store.history()
    saved.db.close()
