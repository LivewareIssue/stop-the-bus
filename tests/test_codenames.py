import json
import os
import random
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

os.environ["TRACKER_TOKEN"] = "test-token"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tracker"))

import codenames  # noqa: E402
import handler as tracker  # noqa: E402
import rooms  # noqa: E402
import word_sets  # noqa: E402
from codenames import ASSASSIN, BLUE, NEUTRAL, RED  # noqa: E402
from rooms import GameError  # noqa: E402
from store import SqliteStore  # noqa: E402

WORDS: list[str] = codenames.ORIGINAL["words"]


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
    monkeypatch.setattr(rooms, "AGENT_TURN_SECONDS", 0)
    return clock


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


class Table:
    """A game played through the site. Everyone is named after their place in the list of keys."""

    def __init__(self, people: int, **settings: Any) -> None:
        created = ok({"op": "create", "kind": "codenames", "name": "P0", "bots": 2} | settings)
        self.game: str = created["game"]
        self.keys: list[str] = [created["key"]]
        for index in range(1, people):
            join = {"op": "join", "game": self.game, "code": created["view"]["join"]}
            self.keys.append(ok(join | {"name": f"P{index}"})["key"])

    def ask(self, person: int, op: str, **body: Any) -> dict[str, Any]:
        return ok({"op": op, "game": self.game, "key": self.keys[person]} | body)

    def view(self, person: int) -> dict[str, Any]:
        return self.ask(person, "state")["view"]

    def act(self, person: int, action: dict[str, Any]) -> dict[str, Any]:
        return self.ask(person, "act", version=self.view(person)["version"], action=action)["view"]

    def refused(self, person: int, action: dict[str, Any]) -> str:
        version = self.view(person)["version"]
        body = {"op": "act", "game": self.game, "key": self.keys[person]}
        status, answer = call(body | {"version": version, "action": action})
        assert status == 400, answer
        return answer["error"]


def four_people(**settings: Any) -> Table:
    """P0 and P1 give the clues of red and blue. P2 and P3 guess."""
    table = Table(4, **settings)
    table.ask(0, "sit", team=RED, clues=True)
    table.ask(1, "sit", team=BLUE, clues=True)
    table.ask(0, "start")
    return table


def position(red: int = 9, blue: int = 8, **changes: Any) -> dict[str, Any]:
    """People only, with red to guess. The cards are red's, then blue's, the neutral ones, and the
    assassin last. All but the last `red` and `blue` of theirs are turned over."""
    doc = codenames.new_game({"name": "P0"})
    names = [(RED, True), (BLUE, True), (RED, False), (BLUE, False)]
    doc["people"] = [{"name": f"P{seat}", "key": f"k{seat}", "seat": seat} for seat in range(4)]
    doc["seats"] = [
        {"name": f"P{seat}", "kind": "human", "team": team, "clues": clues}
        for seat, (team, clues) in enumerate(names)
    ]
    turned = [n < 9 - red for n in range(9)] + [n < 8 - blue for n in range(8)] + [False] * 8
    doc.update(
        phase="guess",
        team=RED,
        words=WORDS[:25],
        key=[RED] * 9 + [BLUE] * 8 + [NEUTRAL] * 7 + [ASSASSIN],
        turned=turned,
        clues=[{"team": RED, "word": "music", "number": 2, "guesses": []}],
    )
    return doc | changes


def guess(doc: dict[str, Any], *cards: int, person: int = 2) -> None:
    for card in cards:
        codenames.act(doc, person, {"type": "guess", "card": card})


# --- the words ---


def test_the_words_fit_on_their_cards_and_agents_know_them() -> None:
    assert len(WORDS) == len({word.lower() for word in WORDS}) == 400
    assert all(word_sets.fits(word) and word.istitle() for word in WORDS)
    assert all(codenames.known(part) for word in WORDS for part in word.split())
    clues = codenames.AGENT_CLUES
    assert len(set(clues)) == len(clues) > 1500
    assert all(codenames.known(clue) == clue for clue in clues)


def test_agents_know_how_words_are_related() -> None:
    like = codenames.likeness
    assert like("Cat", "cat") == pytest.approx(1, abs=0.02)
    assert like("Doctor", "nurse") > like("Doctor", "cheese") + 0.3
    assert like("France", "paris") > like("Lemon", "paris") + 0.3
    assert like("Ice Cream", "dessert") > like("Loch Ness", "dessert") + 0.3
    assert codenames.known("zzyzxian") is None and codenames.known("Basket-ball") == "basketball"


# --- choosing teams ---


def places(view: dict[str, Any]) -> list[tuple[str, bool, int | None]]:
    return [(place["team"], place["clues"], place["person"]) for place in view["places"]]


def test_agents_fill_the_places_people_leave() -> None:
    table = Table(1)
    assert places(table.view(0)) == [
        (RED, True, None),
        (RED, False, 0),
        (BLUE, True, None),
        (BLUE, False, None),
    ]
    table.ask(0, "sit", team=BLUE, clues=True)
    assert places(table.view(0))[2] == (BLUE, True, 0)
    seats = table.ask(0, "start")["view"]["seats"]
    assert [seat["name"] for seat in seats] == ["Agent A", "Agent B", "P0", "Agent C"]


def test_people_join_the_smaller_team_and_can_move() -> None:
    table = Table(3)
    assert places(table.view(2)) == [
        (RED, True, None),
        (RED, False, 0),
        (RED, False, 2),
        (BLUE, True, None),
        (BLUE, False, 1),
    ]
    view = table.ask(0, "sit", team=BLUE, clues=False)["view"]
    assert [p for p in places(view) if p[2] is not None] == [
        (RED, False, 2),
        (BLUE, False, 0),
        (BLUE, False, 1),
    ], "only the person who asked has moved"


def test_a_team_has_one_clue_giver() -> None:
    table = Table(2)
    table.ask(0, "sit", team=RED, clues=True)
    body = {"op": "sit", "game": table.game, "key": table.keys[1], "team": RED, "clues": True}
    status, answer = call(body)
    assert status == 400 and answer["error"] == "P0 is already giving the red team’s clues"
    assert table.ask(0, "sit", team=RED, clues=False)["view"]
    assert call(body)[0] == 200


@pytest.mark.parametrize(
    "wrong", [{"team": "green"}, {"team": None}, {"team": RED, "clues": "yes"}, {"team": [RED]}]
)
def test_places_that_do_not_exist_are_refused(wrong: dict[str, Any]) -> None:
    table = Table(1)
    assert call({"op": "sit", "game": table.game, "key": table.keys[0]} | wrong)[0] == 400


def test_only_the_host_starts_and_nobody_moves_afterwards() -> None:
    table = Table(2)
    start = {"op": "start", "game": table.game}
    assert call(start | {"key": table.keys[1]})[0] == 400
    assert call(start | {"key": table.keys[0]})[0] == 200
    sit = {"op": "sit", "game": table.game, "key": table.keys[1], "team": RED}
    assert call(sit)[0] == 400
    assert call({"op": "bots", "game": table.game, "key": table.keys[0], "bots": 3})[0] == 400


@pytest.mark.parametrize(
    "wrong",
    [
        {"pack": "Missing"},
        {"pack": 1},
        {"limit": 5},
        {"limit": True},
        {"enforce": 1},
        {"money": True},
    ],
)
def test_settings_that_do_not_exist_are_refused(wrong: dict[str, Any]) -> None:
    assert call({"op": "create", "kind": "codenames", "name": "Ann"} | wrong)[0] == 400


# --- the board, and who sees what ---


def test_a_board_has_the_right_words_and_colours() -> None:
    table = four_people()
    view = table.view(0)
    words = [card["word"] for card in view["cards"]]
    assert len(set(words)) == 25 and set(words) <= set(WORDS)
    first = view["team"]
    assert Counter(card["colour"] for card in view["cards"]) == {
        first: 9,
        codenames.other(first): 8,
        NEUTRAL: 7,
        ASSASSIN: 1,
    }
    assert view["left"] == {first: 9, codenames.other(first): 8}


def test_only_clue_givers_see_the_colours_until_the_end() -> None:
    doc = position()
    guess(doc, 0)
    for person, sees in enumerate((True, True, False, False)):
        colours = [card["colour"] for card in codenames.view(doc, person)["cards"]]
        assert colours == (doc["key"] if sees else [RED] + [None] * 24)
        assert ("key" in codenames.view(doc, person)) is False
    guess(doc, 24)
    assert [card["colour"] for card in codenames.view(doc, 3)["cards"]] == doc["key"]


# --- clues ---


def giving(**changes: Any) -> dict[str, Any]:
    return position(phase="clue", clues=[], **changes)


def test_a_clue_is_seen_by_everyone_and_starts_the_guessing() -> None:
    doc = giving()
    codenames.act(doc, 0, {"type": "clue", "word": " Orchestra ", "number": 3})
    for person in range(4):
        view = codenames.view(doc, person)
        assert view["clues"] == [{"team": RED, "word": "Orchestra", "number": 3, "guesses": []}]
        assert view["guesses_left"] == 4
        assert (view["turn"] == person) == (person == 2)


@pytest.mark.parametrize(
    ("word", "number", "why"),
    [
        ("two words", 1, "one word"),
        ("", 1, "one word"),
        ("h2o", 1, "one word"),
        (None, 1, "one word"),
        ("a" * 21, 1, "too long"),
        ("angel", 1, "too close to Angel"),
        ("Angels", 1, "too close to Angel"),
        ("aliens", 1, "too close to Alien"),
        ("appletree", 1, "too close to Apple"),
        ("music", 10, "that many words left"),
        ("music", -1, "that many words left"),
        ("music", True, "how many"),
        ("music", None, "how many"),
    ],
)
def test_clues_that_break_the_rules_are_refused(word: Any, number: Any, why: str) -> None:
    doc = giving(enforce=True)
    with pytest.raises(GameError, match=why):
        codenames.act(doc, 0, {"type": "clue", "word": word, "number": number})
    assert doc["phase"] == "clue" and doc["clues"] == []


def test_a_word_that_has_been_turned_over_can_be_a_clue() -> None:
    doc = giving(red=8)
    assert doc["words"][0] == "Africa"
    codenames.act(doc, 0, {"type": "clue", "word": "africa", "number": 1})
    assert doc["phase"] == "guess"


def test_forms_of_a_word_are_too_close() -> None:
    for clue, word in (("swimming", "Swim"), ("baker", "Bake"), ("Foxes", "Fox")):
        assert codenames.too_close(clue, word)
    for clue, word in (("ice", "Ice Cream"), ("creams", "Ice Cream"), ("divers", "Scuba Diver")):
        assert codenames.too_close(clue, word)
    for clue, word in (("carpet", "Car"), ("water", "Sea"), ("king", "Ring"), ("ice", "Mice")):
        assert not codenames.too_close(clue, word)


def test_a_clue_no_agent_knows_is_refused_only_if_agents_are_guessing() -> None:
    doc = giving()
    codenames.act(doc, 0, {"type": "clue", "word": "zzyzxian", "number": 1})
    doc = giving()
    doc["seats"][2] |= {"kind": "bot", "name": "Agent A"}
    with pytest.raises(GameError, match="Agent A doesn’t know"):
        codenames.act(doc, 0, {"type": "clue", "word": "zzyzxian", "number": 1})


# --- guesses ---


def test_a_team_may_turn_over_one_more_than_the_number() -> None:
    doc = position()
    guess(doc, 0, 1)
    assert (doc["phase"], doc["team"]) == ("guess", RED)
    guess(doc, 2)
    assert (doc["phase"], doc["team"]) == ("clue", BLUE)


def test_there_is_no_limit_after_a_clue_of_none() -> None:
    doc = position(clues=[{"team": RED, "word": "music", "number": 0, "guesses": []}])
    guess(doc, *range(8))
    assert (doc["phase"], doc["team"]) == ("guess", RED)


@pytest.mark.parametrize("card", [9, 17])
def test_a_word_that_is_not_theirs_ends_the_turn(card: int) -> None:
    doc = position()
    guess(doc, card)
    assert (doc["phase"], doc["team"], doc["turned"][card]) == ("clue", BLUE, True)


def test_the_assassin_loses_the_game() -> None:
    doc = position(red=1)
    guess(doc, 24)
    assert (doc["phase"], doc["winner"], doc["games_played"]) == ("game_over", BLUE, 1)


def test_the_last_word_of_either_team_wins_it_the_game() -> None:
    doc = position(red=1)
    guess(doc, 8)
    assert (doc["phase"], doc["winner"]) == ("game_over", RED)
    doc = position(blue=1)
    guess(doc, 16)
    assert (doc["phase"], doc["winner"]) == ("game_over", BLUE), "red found blue's last word"


def test_a_team_can_stop_after_one_guess() -> None:
    doc = position()
    with pytest.raises(GameError, match="at least one"):
        codenames.act(doc, 2, {"type": "stop"})
    guess(doc, 0)
    codenames.act(doc, 2, {"type": "stop"})
    assert (doc["phase"], doc["team"]) == ("clue", BLUE)


@pytest.mark.parametrize("person", [0, 1, 3])
def test_only_the_team_guessing_can_turn_words_over(person: int) -> None:
    doc = position()
    with pytest.raises(GameError, match="not your turn"):
        guess(doc, 0, person=person)


@pytest.mark.parametrize("card", [-1, 25, True, None, "0", 0.0])
def test_cards_that_do_not_exist_are_refused(card: Any) -> None:
    doc = position()
    with pytest.raises(GameError):
        guess(doc, card)
    guess(doc, 0)
    with pytest.raises(GameError, match="already"):
        guess(doc, 0)


def test_only_the_first_of_two_taps_counts() -> None:
    table = Table(5)
    for person, team, clues in ((0, RED, True), (1, BLUE, True), (2, RED, False), (3, RED, False)):
        table.ask(person, "sit", team=team, clues=clues)
    table.ask(4, "sit", team=BLUE, clues=False)
    view = table.ask(0, "start")["view"]
    if view["team"] == BLUE:
        table.act(1, {"type": "clue", "word": "zzyzxian", "number": 1})
        table.act(4, {"type": "guess", "card": [c["colour"] for c in view["cards"]].index(NEUTRAL)})
    view = table.act(0, {"type": "clue", "word": "zzyzxian", "number": 3})
    mine = [n for n, card in enumerate(view["cards"]) if card["colour"] == RED]
    assert table.view(2)["turn"] != table.view(3)["turn"], "it is the turn of both"

    tap = {"op": "act", "game": table.game, "version": view["version"]}
    first = ok(tap | {"key": table.keys[2], "action": {"type": "guess", "card": mine[0]}})
    second = ok(tap | {"key": table.keys[3], "action": {"type": "guess", "card": mine[1]}})
    assert "conflict" not in first and second["conflict"]
    assert second["view"]["clues"][-1]["guesses"] == [mine[0]]


# --- the timer ---


def test_a_turn_passes_when_the_time_runs_out_if_that_is_enforced(clock: Clock) -> None:
    table = four_people(limit=60, enforce=True)
    answer = table.ask(0, "state")
    team = answer["view"]["team"]
    giver, guesser = (0, 2) if team == RED else (1, 3)
    assert answer["agent_in"] == 60 and answer["view"]["time_left"] == 60

    clock.now += 59
    assert table.act(giver, {"type": "clue", "word": "zzyzxian", "number": 1})["time_left"] == 60
    clock.now += 59.5
    assert table.view(guesser)["phase"] == "guess"
    late = table.view(guesser)["version"]
    clock.now += 0.5
    guess = {"type": "guess", "card": 0}
    view = table.ask(guesser, "act", version=late, action=guess)["view"]
    assert (view["phase"], view["time_left"]) == ("clue", 60)
    assert view["team"] != team and not any(card["turned"] for card in view["cards"])

    clock.now += 60
    view = table.view(guesser)
    assert view["team"] == team, "the other team ran out of time to give a clue"
    assert view["clues"][-1] == {
        "team": codenames.other(team),
        "word": "",
        "number": 0,
        "guesses": [],
    }


def test_nobody_has_to_type_a_clue_unless_the_timer_is_enforced(clock: Clock) -> None:
    table = four_people(limit=60)
    team = table.view(0)["team"]
    giver, guesser, waiting = (0, 2, 3) if team == RED else (1, 3, 2)
    assert "not your turn" in table.refused(guesser, {"type": "guess", "card": 0})
    clock.now += 60
    answer = table.ask(guesser, "state")
    view = answer["view"]
    assert "agent_in" not in answer, "nothing else happens by itself"
    assert (view["team"], view["phase"], view["time_left"]) == (team, "clue", 0)
    assert view["turn"] == view["you"] and view["clues"] == []
    assert "not your turn" in table.refused(waiting, {"type": "guess", "card": 0})
    assert "Turn over a word" in table.refused(guesser, {"type": "stop"})
    late = {"type": "clue", "word": "zzyzxian", "number": 1}
    assert "Turn over a word" in table.refused(guesser, late)
    assert "Give a clue" in table.refused(giver, {"type": "guess", "card": 0})
    assert table.view(giver)["turn"] == view["you"] - 1, "it is still their turn as well"

    key = tracker.STORE.get(table.game)["key"]
    mine = [card for card, colour in enumerate(key) if colour == team]
    view = table.act(guesser, {"type": "guess", "card": mine[0]})
    assert view["clues"] == [{"team": team, "word": "", "number": None, "guesses": mine[:1]}]
    assert (view["phase"], view["time_left"]) == ("guess", 60)
    clock.now += 100
    view = table.view(guesser)
    assert (view["team"], view["phase"], view["time_left"]) == (team, "guess", 0)
    for card in mine[1:4]:
        view = table.act(guesser, {"type": "guess", "card": card})
    assert view["team"] == team and view["time_left"] == 0, "nobody said how many"
    view = table.act(guesser, {"type": "stop"})
    assert (view["team"], view["time_left"]) == (codenames.other(team), 60)


def test_a_clue_can_be_typed_after_the_time_is_up(clock: Clock) -> None:
    table = four_people(limit=60)
    giver = 0 if table.view(0)["team"] == RED else 1
    version = table.view(giver)["version"]
    clock.now += 61
    clue = {"type": "clue", "word": "zzyzxian", "number": 1}
    view = table.ask(giver, "act", version=version, action=clue)["view"]
    assert (view["phase"], view["clues"][-1]["word"]) == ("guess", "zzyzxian")
    assert view["time_left"] == 60


@pytest.mark.parametrize("limit", [0, 60])
def test_a_clue_can_be_said_out_loud_with_only_its_number(limit: int) -> None:
    table = four_people(limit=limit)
    giver = 0 if table.view(0)["team"] == RED else 1
    assert table.view(giver)["can_say"]
    assert "how many" in table.refused(giver, {"type": "clue", "word": "", "number": None})
    view = table.act(giver, {"type": "clue", "word": " ", "number": 2})
    assert (view["phase"], view["guesses_left"]) == ("guess", 3)
    assert (view["clues"][-1]["word"], view["clues"][-1]["number"]) == ("", 2)


def test_agents_cannot_hear_a_clue() -> None:
    doc = giving()
    doc["seats"][2]["kind"] = "bot"
    doc["time_up"] = True
    assert not codenames.view(doc, 0)["can_say"] and codenames.acting(doc) == [0]
    with pytest.raises(GameError, match="one word"):
        codenames.act(doc, 0, {"type": "clue", "word": "", "number": 1})


def test_an_agent_gives_its_clue_however_late(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rooms, "AGENT_TURN_SECONDS", 1.5)
    doc = giving(limit=60)
    doc["seats"][0]["kind"] = "bot"
    codenames.start_turn(doc, RED)
    clock.now += 500
    codenames.run(doc)
    assert doc["time_up"] and codenames.acting(doc) == [0]
    clock.now += 10
    codenames.run(doc)
    assert doc["phase"] == "guess" and doc["clues"][-1]["word"] and not doc["time_up"]


def test_nothing_is_timed_unless_it_was_asked_for(clock: Clock) -> None:
    table = four_people()
    clock.now += 10_000
    answer = table.ask(0, "state")
    assert "agent_in" not in answer and answer["view"]["time_left"] is None
    assert answer["view"]["clues"] == []


def test_an_ended_game_has_no_timer(clock: Clock) -> None:
    table = four_people(limit=60)
    answer = table.ask(0, "end")
    assert answer["ended"] and "agent_in" not in answer


def test_a_finished_game_can_be_ended(clock: Clock) -> None:
    table = four_people(limit=60)
    doc = tracker.STORE.get(table.game)
    codenames.finish(doc, RED)
    assert tracker.STORE.update(doc | {"version": doc["version"] + 1}, doc["version"])
    assert table.ask(0, "state")["can_end"] and not table.ask(1, "state")["can_end"]
    answer = table.ask(0, "end")
    assert answer["ended"] and answer["view"]["winner"] == RED and "agent_in" not in answer
    assert table.ask(0, "again", games_played=1)["view"]["phase"] == "game_over"


# --- agents ---


def test_agents_take_their_turns_one_step_at_a_time(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rooms, "AGENT_TURN_SECONDS", 1.5)
    for seed in range(20):
        random.seed(seed)
        table = Table(1)
        answer = table.ask(0, "start")
        if answer["view"]["team"] == BLUE:
            break
    assert answer["agent_in"] == 1.5 and answer["view"]["clues"] == []
    steps = 0
    while answer["view"]["team"] == BLUE:
        before = len(answer["view"]["clues"]), sum(c["turned"] for c in answer["view"]["cards"])
        clock.now += 1.5
        answer = table.ask(0, "state")
        after = len(answer["view"]["clues"]), sum(c["turned"] for c in answer["view"]["cards"])
        assert sum(after) - sum(before) <= 1
        steps += 1
    assert steps >= 2


def test_an_agent_guesses_from_what_everyone_can_see() -> None:
    doc = position(clues=[{"team": RED, "word": "music", "number": 2, "guesses": []}])
    guesses = set()
    for seed in range(20):
        random.Random(seed).shuffle(doc["key"])
        guesses.add(codenames.guess_from_agent(doc))
    assert len(guesses) == 1, "whose words they are makes no difference"


def test_agents_leave_the_guessing_to_people() -> None:
    doc = position()
    doc["seats"].append({"name": "Agent A", "kind": "bot", "team": RED, "clues": False})
    codenames.run(doc)
    assert doc["clues"][-1]["guesses"] == []


def test_agents_give_clues_that_the_rules_allow() -> None:
    sizes: Counter[int] = Counter()
    for seed in range(60):
        rng = random.Random(seed)
        words = rng.sample(WORDS, 25)
        doc = giving(words=words)
        rng.shuffle(doc["key"])
        clue = codenames.clue_from_agent(doc)
        assert codenames.check_clue(doc, clue["word"], clue["number"])
        assert clue["number"] >= 1
        sizes[clue["number"]] += 1
        # The words it means are closer to the clue than the assassin is
        near = sorted(words, key=lambda word: -codenames.likeness(clue["word"], word))
        assert words[doc["key"].index(ASSASSIN)] not in near[: clue["number"]]
    assert sizes[1] < 30, "most first clues are about more than one word"


def test_an_agent_does_not_repeat_a_clue() -> None:
    doc = giving()
    first = codenames.clue_from_agent(doc)["word"]
    doc["clues"] = [{"team": BLUE, "word": first.title(), "number": 1, "guesses": []}]
    assert codenames.clue_from_agent(doc)["word"] != first


@pytest.mark.parametrize("seed", range(12))
def test_whole_games_finish(seed: int) -> None:
    """One or more people who guess at random, with agents in the other places."""
    random.seed(seed)
    rng = random.Random(seed)
    people = 1 + seed % 5
    table = Table(people)
    if seed % 2:
        table.ask(0, "sit", team=RED, clues=True)
    table.ask(0, "start")
    for _ in range(300):
        views = [table.view(person) for person in range(people)]
        if views[0]["phase"] == "game_over":
            break
        person = next(n for n, view in enumerate(views) if view["turn"] == view["you"])
        view = views[person]
        if view["phase"] == "clue":
            table.act(person, {"type": "clue", "word": rng.choice(("music", "food")), "number": 1})
        else:
            up = [n for n, card in enumerate(view["cards"]) if not card["turned"]]
            table.act(person, {"type": "guess", "card": rng.choice(up)})
    view = views[0]
    assert view["phase"] == "game_over" and view["winner"] in codenames.TEAMS
    assert all(card["colour"] for card in view["cards"])


def test_peoples_choices_are_kept_beside_the_agents() -> None:
    doc = giving()
    codenames.act(doc, 0, {"type": "clue", "word": "orchestra", "number": 1})
    guess(doc, 0)
    clue, card = doc["record"]
    assert clue["choice"] == {"word": "orchestra", "number": 1} and clue["agent"]["word"]
    assert card["choice"] == 0 and card["agent"] in range(25) and len(card["words"]) == 25


# --- playing again ---


def test_playing_again_passes_on_the_clues_and_changes_the_words() -> None:
    table = Table(5)  # P0, P2 and P4 are red, with an agent for a clue-giver
    table.ask(0, "sit", team=RED, clues=True)
    table.ask(0, "start")
    givers, words = [], []
    for _ in range(4):
        doc = tracker.STORE.get(table.game)
        givers.append([seat["name"] for seat in doc["seats"] if seat["clues"]])
        words.append(set(doc["words"]))
        codenames.finish(doc, RED)
        codenames.play_again(doc, doc["games_played"] - 1)
        assert doc["phase"] == "game_over", "that game has already been followed by another"
        codenames.play_again(doc, doc["games_played"])
        doc["version"] += 1
        assert tracker.STORE.update(doc, doc["version"] - 1)
    assert [red for red, _ in givers] == ["P0", "P2", "P4", "P0"]
    assert [blue for _, blue in givers] == ["Agent A", "P1", "P3", "Agent A"]
    assert not words[0] & words[1] and not words[1] & words[2]


def test_no_word_comes_back_until_there_are_too_few_left() -> None:
    import_words(words=WORDS[:60])
    table = four_people(pack="Test")
    doc = tracker.STORE.get(table.game)
    for _ in range(3):
        first = set(doc["words"])
        codenames.finish(doc, RED)
        codenames.play_again(doc, doc["games_played"])
        assert len(set(doc["words"])) == 25 and not first & set(doc["words"])
        codenames.finish(doc, RED)
        codenames.play_again(doc, doc["games_played"])  # Ten are left, so they are shuffled again
        assert len(set(doc["words"])) == 25


def test_a_game_from_before_there_was_one_set_of_words_carries_on() -> None:
    table = four_people()
    doc = tracker.STORE.get(table.game)
    for name in ("pool", "dealt", "agents", "enforce", "time_up"):
        del doc[name]
    doc |= {"pack": "food", "used": doc["words"], "version": doc["version"] + 1}
    assert tracker.STORE.update(doc, doc["version"] - 1)
    giver = 0 if doc["team"] == RED else 1
    view = table.act(giver, {"type": "clue", "word": "zzyzxian", "number": 1})
    assert view["phase"] == "guess" and [c["word"] for c in view["cards"]] == doc["words"]
    assert view["enforce"], "as it always was"
    doc = tracker.STORE.get(table.game)
    codenames.finish(doc, RED)
    codenames.play_again(doc, doc["games_played"])
    assert set(doc["words"]) <= set(WORDS)


# --- importing words ---


def words_api(body: object) -> tuple[int, dict[str, Any]]:
    event = {
        "requestContext": {"http": {"method": "POST"}},
        "rawPath": "/test-token/api/words",
        "body": json.dumps(body),
    }
    response = tracker.handler(event)
    return response["statusCode"], json.loads(response["body"])


def import_words(name: Any = "Test", words: Any = WORDS[:30], **details: Any) -> dict[str, Any]:
    body = {"op": "import", "sets": {"name": name, "words": words}} | details
    status, answer = words_api(body)
    assert status == 200, answer
    return answer


def set_names() -> list[str]:
    return [each["name"] for each in words_api({"op": "list"})[1]["sets"]]


def test_an_imported_set_can_be_played_with() -> None:
    mine = [f"Friend {n}" for n in range(25)]
    answer = import_words(" Our  friends ", mine)
    assert answer["added"] == [{"name": "Our friends", "count": 25, "left_out": []}]
    assert answer["sets"] == [
        {"name": "Original", "count": 400, "imported": False},
        {"name": "Our friends", "count": 25, "imported": True},
    ]
    view = four_people(pack="Our friends").view(0)
    assert {card["word"] for card in view["cards"]} == set(mine)


def test_several_sets_can_be_imported_at_once_or_not_at_all() -> None:
    good, bad = {"name": "Good", "words": WORDS[:25]}, {"name": "Bad", "words": WORDS[:24]}
    status, answer = words_api({"op": "import", "sets": [good, bad]})
    assert status == 400 and answer["error"].startswith("Bad has 24 different words")
    assert set_names() == ["Original"]
    assert words_api({"op": "import", "sets": [good, good | {"name": "Also"}]})[0] == 200
    assert set_names() == ["Original", "Also", "Good"]


def test_words_that_do_not_fit_are_left_out_and_repeats_count_once() -> None:
    long = ["Constantinople", "One two three four five", "!!!", "Two\u202elines"]
    answer = import_words(words=[*WORDS[:26], *long, "", "  ", WORDS[0].upper(), "Scuba  Diver"])
    assert answer["added"] == [{"name": "Test", "count": 27, "left_out": long}]
    assert "Scuba Diver" in tracker.STORE.word_set("test")


def test_replacing_a_set_has_to_be_agreed_to() -> None:
    import_words("Films")
    answer = import_words("films", WORDS[50:90])
    assert answer["taken"] == ["Films"] and "added" not in answer
    assert tracker.STORE.word_set("Films") == WORDS[:30]
    import_words("films", WORDS[50:90], replace=True)
    assert tracker.STORE.word_set("Films") == WORDS[50:90] and set_names()[1:] == ["films"]


def test_a_game_keeps_its_words_when_the_set_is_removed() -> None:
    import_words()
    table = four_people(pack="Test")
    status, answer = words_api({"op": "remove", "name": "Test"})
    assert status == 200 and len(answer["sets"]) == 1
    doc = tracker.STORE.get(table.game)
    codenames.finish(doc, RED)
    codenames.play_again(doc, doc["games_played"])
    assert set(doc["words"]) <= set(WORDS[:30])
    body = {"op": "create", "kind": "codenames", "name": "Ann", "pack": "Test"}
    assert call(body) == (400, {"error": "That set of words has gone. Choose another"})
    assert words_api({"op": "remove", "name": "Test"})[0] == 400
    assert words_api({"op": "remove", "name": "Original"})[0] == 400


@pytest.mark.parametrize(
    "sets",
    [
        None,
        [],
        "words",
        WORDS,
        {"words": WORDS},
        {"name": "Test"},
        {"name": " ", "words": WORDS},
        {"name": 1, "words": WORDS},
        {"name": "Test", "words": "Holly"},
        {"name": "Test", "words": [*WORDS, 7]},
        {"name": "Test", "words": [f"Word {n}" for n in range(2001)]},
        {"name": "x" * 31, "words": WORDS},
        {"name": "original", "words": WORDS},
        [{"name": "Test", "words": WORDS}, {"name": "TEST", "words": WORDS}],
    ],
)
def test_anything_else_is_refused(sets: object) -> None:
    status, answer = words_api({"op": "import", "sets": sets})
    assert status == 400 and answer["error"]
    assert set_names() == ["Original"]


def test_agents_only_play_with_the_original_words() -> None:
    import_words()
    table = Table(3, pack="Test")
    view = table.ask(0, "sit", team=RED, clues=True)["view"]
    assert (view["agents"], view["bots"], view["ready"]) == (False, 0, False)
    start = {"op": "start", "game": table.game, "key": table.keys[0]}
    status, answer = call(start)
    assert status == 400 and "needs a clue-giver" in answer["error"]

    join = {"op": "join", "game": table.game, "code": view["join"], "name": "P3"}
    table.keys.append(ok(join)["key"])
    table.ask(1, "sit", team=BLUE, clues=True)
    assert table.view(0)["ready"], "people who haven't chosen go where they are needed"
    table.ask(3, "sit", team=RED, clues=False)
    table.ask(2, "sit", team=RED, clues=False)
    assert not table.view(0)["ready"], "nobody is guessing for blue"
    assert call(start)[0] == 400
    table.ask(3, "sit", team=BLUE, clues=False)
    assert table.view(0)["ready"]
    seats = ok(start)["view"]["seats"]
    assert [seat["kind"] for seat in seats] == ["human"] * 4

    # Whatever a phone says, agents can't be added, and nothing they think is noted
    made = {"op": "create", "kind": "codenames", "pack": "Test", "agents": True, "words": ["x"]}
    assert not ok(made)["view"]["agents"]
    view = table.view(0)
    giver = 0 if view["team"] == RED else 1
    table.act(giver, {"type": "clue", "word": "zzyzxian", "number": 1})
    assert tracker.STORE.decisions(table.game) == []


def test_a_site_without_a_database_only_has_the_original_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tracker.STORE, "keeps_accounts", False, raising=False)
    assert set_names() == ["Original"]
    body = {"op": "import", "sets": {"name": "Test", "words": WORDS}}
    assert words_api(body)[0] == 400
    assert four_people().view(0)["phase"] == "clue"


def test_imported_words_are_backed_up(tmp_path: Path) -> None:
    import_words()
    tracker.STORE.back_up(tmp_path / "copy.db")
    copy = SqliteStore(tmp_path / "copy.db")
    assert copy.word_sets() == [("Test", 30)]
    copy.db.close()
