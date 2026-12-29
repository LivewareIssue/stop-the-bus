"""Codenames, for two teams of people and agents.

The rules this plays by:

- 25 words are laid out. The team that starts has 9 of them, the other team has 8, 7 are nobody's,
  and one is the assassin. Only the clue-giver of each team can see which is which.
- On a team's turn its clue-giver gives a clue: one word, and how many of the team's words it is
  about. It can't be a form of a word that is still face up.
- The rest of the team then turns over one word at a time. The first tap counts. They have to turn
  over at least one, and may turn over one more than the number. After 0 there is no limit.
- Turning over a word that isn't theirs ends their turn. Turning over the assassin loses the game.
- A team wins as soon as all its words are face up, whoever turned over the last one.
- There can be a time limit for each clue, and for each team's guesses. If the host chose to
  `enforce` it, the turn passes to the other team when it runs out.
- Otherwise it is only there to be seen, and people in the same room can play out loud. A
  clue-giver may give just the number, and once the time for a clue is up the team can guess
  without one. Agents can't hear, so a clue for them always has to be typed.
- Playing again passes the job of giving clues to the next in each team.

People choose their team in the waiting room, and whether to give its clues. Both teams need a
clue-giver and somebody to guess. Agents fill whatever is left, but only if the game is played with
the original words, because they may not know any others. An agent leaves the guessing to the people
on its team, if there are any.

The original words are in `codenames_words.json`, and `word_sets.py` looks after any that people
import. Agents choose their clues from `codenames_clues.txt`. What they know about words is
in `codenames_vectors.bin`, which `training/codenames_vectors.py` makes.
"""

import functools
import json
import math
import random
import re
from pathlib import Path

import rooms
from rooms import HOST, Doc, GameError

KIND: str = "codenames"
MIN_PLAYERS: int = 4
MAX_PLAYERS: int = 10

RED, BLUE = "red", "blue"
TEAMS: tuple[str, ...] = (RED, BLUE)
NEUTRAL, ASSASSIN = "neutral", "assassin"
BOARD_SIZE: int = 25
FIRST_TEAM_WORDS: int = 9
SECOND_TEAM_WORDS: int = 8
CLUE, GUESS = "clue", "guess"

# How long each clue, and each team's guesses, may take. 0 is as long as they like
TIME_LIMITS: tuple[int, ...] = (0, 60, 120, 180)
MAX_CLUE_LENGTH: int = 20
ONE_WORD: re.Pattern[str] = re.compile(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*")
MAX_RECORDED_DECISIONS: int = 600
MAX_STEPS_PER_REQUEST: int = 2000

HERE: Path = Path(__file__).parent


# The set of words that comes with the game, in the same form as the ones people import
ORIGINAL: Doc = json.loads((HERE / "codenames_words.json").read_text(encoding="utf-8"))
AGENT_CLUES: list[str] = (HERE / "codenames_clues.txt").read_text(encoding="utf-8").split()


def other(team: str) -> str:
    return BLUE if team == RED else RED


# --- choosing teams ---


def new_game(settings: Doc) -> Doc:
    """A new waiting room for a game of Codenames. The handler finds the `words` to play with, and
    says whether `agents` can."""
    limit: object = settings.get("limit", 0)
    if isinstance(limit, bool) or limit not in TIME_LIMITS:
        raise GameError("Unknown time limit")
    enforce: object = settings.get("enforce", False)
    if not isinstance(enforce, bool):
        raise GameError("Whether to enforce the timer must be true or false")
    # Agents take the places that people leave, so nobody chooses how many there are
    doc: Doc = rooms.new_room(KIND, settings.get("name"), 0, MAX_PLAYERS)
    return doc | {
        "limit": limit,
        "enforce": enforce,
        # Whether the time for this turn has run out, if that isn't enforced
        "time_up": False,
        "agents": settings.get("agents", True),
        **shuffled(settings.get("words", ORIGINAL["words"])),
        "words": [],
        "key": [],
        "turned": [],
        "team": None,
        "clues": [],
        "winner": None,
        "turn_ends": None,
    }


def shuffled(words: list[str]) -> Doc:
    """The words to play with in the order they will be dealt, and how many have been."""
    return {"pool": random.sample(words, len(words)), "dealt": 0}


def upgrade(doc: Doc) -> None:
    """Games saved when there were several packs of words carry on with the original ones, and
    those saved when the timer was always enforced carry on that way."""
    doc.setdefault("enforce", True)
    doc.setdefault("time_up", False)
    if "pool" not in doc:
        doc.update(shuffled(ORIGINAL["words"]), agents=True)
        del doc["pack"], doc["used"]


def teams_of(doc: Doc) -> list[str]:
    """Everybody's team. Until people choose one, each goes to whichever has fewer."""
    teams: list[str] = [info["team"] for info in doc["people"] if "team" in info]
    found: list[str] = []
    for info in doc["people"]:
        if "team" in info:
            found.append(info["team"])
            continue
        found.append(min(TEAMS, key=teams.count))
        teams.append(found[-1])
    return found


def places(doc: Doc) -> list[Doc]:
    """Every place in both teams, clue-givers first, and who has it. None is an agent, or nobody
    yet if agents can't play."""
    teams: list[str] = teams_of(doc)
    found: list[Doc] = []
    for team in TEAMS:
        members: list[int] = [person for person, theirs in enumerate(teams) if theirs == team]
        giver: int | None = next((p for p in members if doc["people"][p].get("clues")), None)
        guessers: list[int | None] = [p for p in members if p != giver] or [None]
        for index, person in enumerate([giver, *guessers]):
            found.append({"team": team, "clues": index == 0, "person": person})
    return found


def sit(doc: Doc, person: int, request: Doc) -> None:
    """Choose a team, and whether to give its clues."""
    team, clues = request.get("team"), request.get("clues", False)
    if doc["phase"] != "lobby":
        raise GameError("That game has already started")
    if team not in TEAMS or not isinstance(clues, bool):
        raise GameError("Choose a place in the red or the blue team")
    # Everyone else stays where they were shown
    for info, theirs in zip(doc["people"], teams_of(doc), strict=True):
        info["team"] = theirs
    for index, info in enumerate(doc["people"]):
        if clues and index != person and info["team"] == team and info.get("clues"):
            raise GameError(f"{info['name']} is already giving the {team} team’s clues")
    doc["people"][person].update(team=team, clues=clues)


def start(doc: Doc, person: int) -> None:
    """Seat everyone and lay out the words. Asking twice does it once."""
    if doc["phase"] != "lobby":
        return
    if person != HOST:
        raise GameError("Only the host can start the game")
    everyone: list[Doc] = places(doc)
    if not doc["agents"] and any(place["person"] is None for place in everyone):
        raise GameError("Each team needs a clue-giver and somebody to guess")
    agents: int = 0
    doc["seats"] = []
    for place in everyone:
        seat: Doc = {"team": place["team"], "clues": place["clues"]}
        if place["person"] is None:
            seat |= {"name": f"Agent {chr(ord('A') + agents)}", "kind": "bot"}
            agents += 1
        else:
            info: Doc = doc["people"][place["person"]]
            info["seat"] = len(doc["seats"])
            seat |= {"name": info["name"], "kind": "human"}
        doc["seats"].append(seat)
    begin_game(doc)


def begin_game(doc: Doc) -> None:
    # No word comes back until there are too few left
    if doc["dealt"] + BOARD_SIZE > len(doc["pool"]):
        doc.update(shuffled(doc["pool"]))
    doc["words"] = doc["pool"][doc["dealt"] : doc["dealt"] + BOARD_SIZE]
    doc["dealt"] += BOARD_SIZE

    first: str = random.choice(TEAMS)
    key: list[str] = [first] * FIRST_TEAM_WORDS + [other(first)] * SECOND_TEAM_WORDS + [ASSASSIN]
    key += [NEUTRAL] * (BOARD_SIZE - len(key))
    random.shuffle(key)
    doc.update(key=key, turned=[False] * BOARD_SIZE, clues=[], winner=None)
    start_turn(doc, first)
    run(doc)


# --- playing ---


def start_clock(doc: Doc, seconds: int) -> None:
    doc["time_up"] = False
    rooms.start_clock(doc, seconds)


def start_turn(doc: Doc, team: str) -> None:
    doc.update(team=team, phase=CLUE)
    start_clock(doc, doc["limit"])


def words_left(doc: Doc, team: str) -> int:
    cards = zip(doc["key"], doc["turned"], strict=True)
    return sum(colour == team and not turned for colour, turned in cards)


def face_up(doc: Doc) -> list[str]:
    """The words nobody has turned over yet."""
    return [word for word, turned in zip(doc["words"], doc["turned"], strict=True) if not turned]


def guesses_left(doc: Doc) -> int:
    clue: Doc = doc["clues"][-1]
    allowed: int = clue["number"] + 1 if clue["number"] else BOARD_SIZE
    return allowed - len(clue["guesses"])


def listening(doc: Doc) -> list[int]:
    """The people guessing for the team whose turn it is, who can hear a clue that isn't typed."""
    return [
        index
        for index, seat in enumerate(doc["seats"])
        if seat["team"] == doc["team"] and not seat["clues"] and seat["kind"] == "human"
    ]


def acting(doc: Doc) -> list[int]:
    """The seats that can act now: a clue-giver, or everyone guessing for a team. Agents only
    guess if there is nobody else to. Once the time for a person's clue is up, both can."""
    seats: list[int] = [
        index
        for index, seat in enumerate(doc["seats"])
        if seat["team"] == doc["team"] and seat["clues"] == (doc["phase"] == CLUE)
    ]
    people: list[int] = [seat for seat in seats if doc["seats"][seat]["kind"] == "human"]
    if people and doc["phase"] == CLUE and doc["time_up"]:
        people += listening(doc)
    return people or seats


def root(word: str) -> str:
    """A word without its ending, so that swim, swims, swimmer and swimming come out the same."""
    word = re.sub(r"[-'’]", "", word.lower())
    for ending in ("ing", "ers", "er", "ed", "es", "s", "y", "e"):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            word = word.removesuffix(ending)
            break
    return word[:-1] if len(word) > 3 and word[-1] == word[-2] else word


def too_close(clue: str, card: str) -> bool:
    """Whether a clue is a form of a word on the board, or one is part of the other. Some cards
    have more than one word on them."""
    for word in card.lower().split():
        first, second = sorted((clue.lower(), word), key=len)
        if root(first) == root(second) or (len(first) >= 4 and first in second):
            return True
    return False


def give_clue(doc: Doc, word: str, number: int | None) -> None:
    """Move on to the guessing. A clue that nobody typed has no word, and perhaps no number."""
    doc["clues"].append({"team": doc["team"], "word": word, "number": number, "guesses": []})
    doc["phase"] = GUESS
    start_clock(doc, doc["limit"])


def turn_over(doc: Doc, card: int) -> None:
    team, colour = doc["team"], doc["key"][card]
    doc["turned"][card] = True
    doc["clues"][-1]["guesses"].append(card)
    finished: list[str] = [name for name in TEAMS if not words_left(doc, name)]
    if colour == ASSASSIN:
        finish(doc, other(team))
    elif finished:
        finish(doc, finished[0])
    elif colour != team or not guesses_left(doc):
        start_turn(doc, other(team))


def finish(doc: Doc, winner: str) -> None:
    doc.update(phase="game_over", winner=winner)
    doc["games_played"] += 1
    start_clock(doc, 0)


# --- the agents ---


@functools.cache
def meanings() -> tuple[dict[str, int], bytes]:
    """The words the agents know, and what they mean: a row of numbers for each, two to a byte.
    Words that are used in the same places have similar numbers."""
    names, _, numbers = (HERE / "codenames_vectors.bin").read_bytes().partition(b"\n")
    return {word: index for index, word in enumerate(names.decode().split())}, numbers


def known(word: str) -> str | None:
    """How the agents know a word, or None if they don't."""
    words, _ = meanings()
    word = word.lower().replace("’", "'")
    forms: tuple[str, ...] = (word, re.sub(r"[-']", "", word), word.removesuffix("'s"))
    return next((form for form in forms if form in words), None)


@functools.lru_cache(maxsize=4096)
def meaning(card: str) -> list[float]:
    """The numbers for what is on a card, which has to be something the agents know. A card with
    more than one word is about all of them."""
    words, numbers = meanings()
    size: int = len(numbers) // len(words)
    places: list[int] = [words[known(part) or part] for part in card.split()]
    # Each number is a hexadecimal digit, with 8 for nothing
    rows = (numbers[place * size : (place + 1) * size].hex() for place in places)
    digits = zip(*rows, strict=True)
    added: list[int] = [sum(int(digit, 16) - 8 for digit in same) for same in digits]
    length: float = math.hypot(*added)
    return [number / length for number in added]


def likeness(first: str, second: str) -> float:
    """How closely two words are related: 1 for the same word, and about 0 for no connection."""
    return math.sumprod(meaning(first), meaning(second))


# How much closer to the clue an agent wants its own words than each of the others
MARGINS: dict[str, float] = {NEUTRAL: 0.0, "theirs": 0.03, ASSASSIN: 0.18}
# How far apart two words have to be before it is fairly sure which one a person would choose
UNSURE: float = 0.05
# How alike a clue and a word are when only half of people would see the connection
SEEN_BY_HALF: float = 0.28
MOST_WORDS: int = 4
# How sure an agent wants to be of a word before it counts it in the clue
SURE_ENOUGH: float = 0.5


def likely(gap: float) -> float:
    """The chance that a person sees a difference in likeness the same way the agent does."""
    return 1 / (1 + math.exp(-gap / UNSURE))


def agent_clue(words: list[str], colours: list[str], team: str, given: list[str]) -> Doc:
    """The clue an agent would give, from the words still face up and whose they are. It looks for
    a word that is closer to several of its own team's words than to any of the others."""
    mine = [meaning(word) for word, colour in zip(words, colours, strict=True) if colour == team]
    rest: list[tuple[list[float], float]] = [
        (meaning(word), MARGINS.get(colour, MARGINS["theirs"]))
        for word, colour in zip(words, colours, strict=True)
        if colour != team
    ]
    best: tuple[float, str, int] = (-1.0, "", 1)
    for clue in AGENT_CLUES:
        if clue in given:
            continue
        numbers: list[float] = meaning(clue)
        close = sorted((math.sumprod(numbers, word) for word in mine), reverse=True)
        if likely(close[0] - SEEN_BY_HALF) <= best[0] / MOST_WORDS:
            continue  # Even if all went well it couldn't beat the best so far
        danger = max((math.sumprod(numbers, word) + margin for word, margin in rest), default=0.0)
        value, chance, number = 0.0, 1.0, 0
        for word in close[:MOST_WORDS]:
            sure: float = likely(word - SEEN_BY_HALF) * likely(word - danger)
            if number and sure < SURE_ENOUGH:
                break
            chance *= sure
            value += chance
            number += 1
        if value > best[0] and not any(too_close(clue, word) for word in words):
            best = (value, clue, number)
    return {"word": best[1], "number": best[2]}


# Two agents know exactly the same things about words, so without a little misjudgement they would
# never misunderstand each other
MISJUDGEMENT: float = 0.09
# How closely a word must fit an earlier clue to use the extra guess on it
WORTH_ANOTHER: float = 0.4


def agent_guess(words: list[str], clues: list[Doc], mood: str) -> str | None:
    """The word an agent would turn over next, or None to stop. It only knows what everyone can
    see: the words still face up, and its own team's clues with the number of words turned over
    for each. `mood` decides how it misjudges the words, which stays the same all game."""

    def closest(clue: str) -> tuple[float, str]:
        def judged(word: str) -> float:
            slip: float = random.Random(f"{mood} {clue} {word}").gauss(0, MISJUDGEMENT)
            return likeness(clue, word) + slip

        return max((judged(word), word) for word in words)

    *earlier, latest = clues
    if latest["found"] < max(latest["number"], 1):
        return closest(latest["word"])[1]
    if latest["number"] == 0:
        return None
    # It has found them all, and has a guess to spare for a word that an earlier clue was about
    unfinished = [closest(clue["word"]) for clue in earlier if clue["found"] < clue["number"]]
    fit, word = max(unfinished, default=(0.0, ""))
    return word if fit >= WORTH_ANOTHER else None


def clue_from_agent(doc: Doc) -> Doc:
    colours = [c for c, turned in zip(doc["key"], doc["turned"], strict=True) if not turned]
    given: list[str] = [clue["word"].lower() for clue in doc["clues"] if clue["word"]]
    return agent_clue(face_up(doc), colours, doc["team"], given)


def guess_from_agent(doc: Doc) -> int | None:
    """The card an agent would turn over next, or None to end the turn."""
    clues: list[Doc] = [
        {
            "word": clue["word"],
            "number": clue["number"],
            "found": sum(doc["key"][card] == clue["team"] for card in clue["guesses"]),
        }
        for clue in doc["clues"]
        if clue["team"] == doc["team"] and clue["word"] and known(clue["word"])
    ]
    word: str | None = agent_guess(face_up(doc), clues, f"{doc['id']} {doc['games_played']}")
    return None if word is None else doc["words"].index(word)


def run(doc: Doc) -> None:
    """Pass on a turn that has run out of time, if that is enforced, and let agents act, until a
    person is needed or somebody wins."""
    for _ in range(MAX_STEPS_PER_REQUEST):
        if doc["phase"] not in (CLUE, GUESS):
            return
        if rooms.out_of_time(doc) and not doc["enforce"]:
            doc.update(time_up=True, turn_ends=None)
        if rooms.out_of_time(doc):
            if doc["phase"] == CLUE:
                give_clue(doc, "", 0)
            doc["agent_due"] = None
            start_turn(doc, other(doc["team"]))
            continue
        if any(doc["seats"][seat]["kind"] == "human" for seat in acting(doc)):
            return
        if not rooms.agent_ready(doc):
            return
        if doc["phase"] == CLUE:
            give_clue(doc, **clue_from_agent(doc))
            continue
        card: int | None = guess_from_agent(doc)
        if card is None:
            start_turn(doc, other(doc["team"]))
        else:
            turn_over(doc, card)

    raise GameError("The agents did not finish their turns")


# --- what people do ---


def record_decision(doc: Doc, seat: int, choice: object) -> None:
    """Keep what a person chose beside what the agent would have done, for calibration."""
    if not doc["agents"]:
        return
    if doc["decisions"] + len(doc["record"]) >= MAX_RECORDED_DECISIONS:
        return
    clues: bool = doc["phase"] == CLUE
    if not clues and known(doc["clues"][-1]["word"]) is None:
        return
    doc["record"].append(
        {
            "game": doc["games_played"] + 1,
            "seat": seat,
            "type": doc["phase"],
            "words": face_up(doc),
            "colours": [c for c, up in zip(doc["key"], doc["turned"], strict=True) if not up],
            "clue": None if clues else doc["clues"][-1],
            "choice": choice,
            "agent": clue_from_agent(doc) if clues else guess_from_agent(doc),
        }
    )


def can_say(doc: Doc) -> bool:
    """Whether the clue can be given out loud, leaving only its number to choose."""
    return not doc["enforce"] and bool(listening(doc))


def check_clue(doc: Doc, word: object, number: object) -> tuple[str, int]:
    said: bool = isinstance(word, str) and not word.strip() and can_say(doc)
    if not isinstance(word, str) or not (said or ONE_WORD.fullmatch(word.strip())):
        raise GameError("A clue is one word, with only letters in it")
    word = word.strip()
    if len(word) > MAX_CLUE_LENGTH:
        raise GameError("That word is too long")
    if not isinstance(number, int) or isinstance(number, bool):
        raise GameError("Choose how many words the clue is about")
    if not 0 <= number <= words_left(doc, doc["team"]):
        raise GameError("Your team doesn’t have that many words left")
    if said:
        return "", number
    for card in face_up(doc):
        if too_close(word, card):
            raise GameError(f"“{word}” is too close to {card}, which is on the board")
    guessers = [seat for seat in doc["seats"] if seat["team"] == doc["team"] and not seat["clues"]]
    if all(seat["kind"] == "bot" for seat in guessers) and known(word) is None:
        raise GameError(f"{guessers[0]['name']} doesn’t know the word “{word}”")
    return word, number


def act(doc: Doc, person: int, action: object) -> None:
    """Apply one action by a person, then let the agents play on."""
    if not isinstance(action, dict):
        raise GameError("Expected an action")
    if doc["phase"] not in (CLUE, GUESS):
        raise GameError("There is no game in play")
    if rooms.out_of_time(doc) and doc["enforce"]:
        run(doc)  # Too late. They are shown whose turn it is now
        return

    seat: int = doc["people"][person]["seat"]
    if seat not in acting(doc):
        raise GameError("It is not your turn")

    kind: object = action.get("type")
    gives_clues: bool = doc["seats"][seat]["clues"]
    if doc["phase"] == CLUE and kind == "guess" and not gives_clues:
        give_clue(doc, "", None)  # They heard it, and nobody has typed it

    if doc["phase"] == CLUE and kind == "clue" and gives_clues:
        word, number = check_clue(doc, action.get("word"), action.get("number"))
        if word:
            record_decision(doc, seat, {"word": word, "number": number})
        give_clue(doc, word, number)

    elif doc["phase"] == GUESS and kind == "guess":
        card: object = action.get("card")
        if not isinstance(card, int) or isinstance(card, bool) or not 0 <= card < BOARD_SIZE:
            raise GameError("That is not one of the words")
        if doc["turned"][card]:
            raise GameError("That word has already been turned over")
        record_decision(doc, seat, card)
        turn_over(doc, card)

    elif doc["phase"] == GUESS and kind == "stop":
        if not doc["clues"][-1]["guesses"]:
            raise GameError("Turn over at least one word first")
        record_decision(doc, seat, None)
        start_turn(doc, other(doc["team"]))

    else:
        clue_next: bool = doc["phase"] == CLUE and gives_clues
        raise GameError("Give a clue" if clue_next else "Turn over a word, or stop")

    run(doc)


def advance(doc: Doc, request: Doc) -> None:
    """Nothing to move on to: a game of Codenames is a single board."""


def play_again(doc: Doc, games_played: object) -> None:
    """Start a fresh game with the same teams, and the next clue-giver in each. Asking twice
    starts one game."""
    if doc["phase"] != "game_over" or games_played != doc["games_played"]:
        return
    for team in TEAMS:
        members: list[Doc] = [seat for seat in doc["seats"] if seat["team"] == team]
        giver: int = next(index for index, seat in enumerate(members) if seat["clues"])
        members[giver]["clues"] = False
        members[(giver + 1) % len(members)]["clues"] = True
    begin_game(doc)


# --- what one person is allowed to see ---


def view(doc: Doc, person: int) -> Doc:
    if doc["phase"] == "lobby":
        everyone: list[Doc] = places(doc)
        empty: int = sum(place["person"] is None for place in everyone)
        room: Doc = rooms.lobby_view(doc, person, MIN_PLAYERS, MAX_PLAYERS)
        return room | {
            "places": everyone,
            "agents": doc["agents"],
            "bots": empty if doc["agents"] else 0,
            "ready": doc["agents"] or not empty,
        }

    seat: int = doc["people"][person]["seat"]
    playing: bool = doc["phase"] in (CLUE, GUESS)
    turns: list[int] = acting(doc) if playing else []
    sees_all: bool = doc["seats"][seat]["clues"] or not playing
    cards = zip(doc["words"], doc["key"], doc["turned"], strict=True)
    return {
        "id": doc["id"],
        "kind": KIND,
        "version": doc["version"],
        "you": seat,
        "host": person == HOST,
        "phase": doc["phase"],
        "games_played": doc["games_played"],
        # Anyone guessing for a team can act, so each of them is told it is their turn
        "turn": seat if seat in turns else turns[0] if turns else None,
        "team": doc["team"],
        "seats": doc["seats"],
        "cards": [
            {"word": word, "turned": turned, "colour": colour if turned or sees_all else None}
            for word, colour, turned in cards
        ],
        "left": {team: words_left(doc, team) for team in TEAMS},
        "clues": doc["clues"],
        "guesses_left": guesses_left(doc) if doc["phase"] == GUESS else 0,
        "time_left": 0 if doc["time_up"] else rooms.time_left(doc),
        "enforce": doc["enforce"],
        "can_say": playing and can_say(doc),
        "winner": doc["winner"],
    }
