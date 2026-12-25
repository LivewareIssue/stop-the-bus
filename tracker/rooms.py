"""Waiting rooms: the part of an online game that is the same whatever is being played.

A game starts as a room. Whoever created it is the host; other people join through one shared
link; the host chooses how many agents sit in and then starts. From then on each person is
identified by a secret key that is part of their own link.

A room is a JSON document. The game being played adds its own fields to the same document.
"""

import re
import secrets
import time
from typing import Any

type Doc = dict[str, Any]

HOST: int = 0
MAX_NAME_LENGTH: int = 14
GAME_LIFETIME_SECONDS: int = 14 * 24 * 60 * 60
# How long an agent takes over each turn, so that people can follow what it does
AGENT_TURN_SECONDS: float = 1.5


# An avatar is a few short choices. `avatar.js` decides what they mean, and draws nothing it does
# not recognise
MAX_LOOK_CHOICES: int = 30
LOOK_WORD: re.Pattern[str] = re.compile(r"#?[A-Za-z0-9]{1,16}")


class GameError(ValueError):
    """A request that cannot be applied to the game as it stands."""


def clean_name(name: object, fallback: str) -> str:
    if not isinstance(name, str):
        return fallback
    return " ".join(name.split())[:MAX_NAME_LENGTH] or fallback


def clean_look(look: object) -> dict[str, str] | None:
    """Somebody's avatar, to show to everyone in the game. None if they have none."""
    if not isinstance(look, dict) or len(look) > MAX_LOOK_CHOICES:
        return None
    words: list[object] = [*look.keys(), *look.values()]
    if not all(isinstance(word, str) and LOOK_WORD.fullmatch(word) for word in words):
        return None
    return look


def looks(doc: Doc) -> Doc:
    """Everyone's avatar, as part of an answer: by seat, or by person in the waiting room."""
    if doc["phase"] == "lobby":
        return {"looks": [info.get("look") for info in doc["people"]]}
    by_seat: dict[int, Doc | None] = {info["seat"]: info.get("look") for info in doc["people"]}
    return {"looks": [by_seat.get(seat) for seat in range(len(doc["seats"]))]}


def check_bots(bots: object, people: int, max_players: int) -> int:
    if not isinstance(bots, int) or isinstance(bots, bool) or bots < 0:
        raise GameError("The number of agents must be a whole number")
    if people + bots > max_players:
        raise GameError(f"A game can have at most {max_players} players")
    return bots


def new_room(kind: str, host_name: object, bots: object, max_players: int) -> Doc:
    now: int = int(time.time())
    return {
        "id": secrets.token_urlsafe(9),
        "kind": kind,
        "version": 0,
        "created": now,
        "expires": now + GAME_LIFETIME_SECONDS,
        "phase": "lobby",
        # Anyone with this code can take a place until the host starts the game
        "join": secrets.token_urlsafe(9),
        "people": [{"name": clean_name(host_name, "Player 1"), "key": secrets.token_urlsafe(12)}],
        "bots": check_bots(bots, 1, max_players),
        "seats": [],
        "games_played": 0,
        # When the agent whose turn it is will play, or None if it is not an agent's turn
        "agent_due": None,
        # Decisions made during the current request. The caller files them away separately,
        # so the game document stays small however long people play.
        "record": [],
        "decisions": 0,
    }


def person_of(doc: Doc, key: object) -> int:
    for person, info in enumerate(doc["people"]):
        if isinstance(key, str) and secrets.compare_digest(
            info["key"].encode("utf-8"), key.encode("utf-8")
        ):
            return person
    raise GameError("That link is not for this game")


def join_room(doc: Doc, code: object, name: object, max_players: int) -> str:
    """Take a place in the waiting room. Returns the new person's own key."""
    if not isinstance(code, str) or not secrets.compare_digest(
        doc["join"].encode("utf-8"), code.encode("utf-8")
    ):
        raise GameError("That link is not for this game")
    if doc["phase"] != "lobby":
        raise GameError("That game has already started")
    if len(doc["people"]) + doc["bots"] >= max_players:
        raise GameError("That game is full")

    taken: set[str] = {info["name"] for info in doc["people"]}
    wanted: str = clean_name(name, f"Player {len(doc['people']) + 1}")
    chosen: str = wanted
    suffix: int = 2
    while chosen in taken:
        chosen = f"{wanted[: MAX_NAME_LENGTH - 2]} {suffix}"
        suffix += 1

    key: str = secrets.token_urlsafe(12)
    doc["people"].append({"name": chosen, "key": key})
    return key


def set_bots(doc: Doc, person: int, bots: object, max_players: int) -> None:
    if doc["phase"] != "lobby":
        raise GameError("That game has already started")
    if person != HOST:
        raise GameError("Only the host can change the agents")
    doc["bots"] = check_bots(bots, len(doc["people"]), max_players)


def end_game(doc: Doc, person: int) -> None:
    """Stop the game for good, for everyone in it."""
    if person != HOST:
        raise GameError("Only the host can end the game")
    if doc["phase"] == "game_over":
        raise GameError("That game has already finished")
    doc["ended"] = True
    doc["agent_due"] = None
    if "turn_ends" in doc:
        start_clock(doc, 0)


def ending(doc: Doc, person: int) -> Doc:
    """Whether the game has been ended, and whether this person could do that, as part of an
    answer."""
    ended: bool = doc.get("ended", False)
    can_end: bool = person == HOST and not ended and doc["phase"] != "game_over"
    return {"ended": ended, "can_end": can_end}


def seat_everyone(doc: Doc, person: int, min_players: int) -> None:
    """Fix the seating as the game starts: agents spread evenly between the people, with the
    host in the first seat."""
    if person != HOST:
        raise GameError("Only the host can start the game")

    people: int = len(doc["people"])
    bots: int = doc["bots"]
    if people + bots < min_players:
        raise GameError(
            f"A game needs at least {min_players} players. "
            "Add an agent or wait for someone to join."
        )

    order: list[tuple[float, int, int]] = sorted(
        [(index / people, 0, index) for index in range(people)]
        + [((index + 0.5) / bots, 1, index) for index in range(bots)]
    )
    doc["seats"] = []
    for _, is_bot, index in order:
        if is_bot:
            doc["seats"].append({"name": f"Agent {chr(ord('A') + index)}", "kind": "bot"})
        else:
            doc["people"][index]["seat"] = len(doc["seats"])
            doc["seats"].append({"name": doc["people"][index]["name"], "kind": "human"})


def agent_ready(doc: Doc) -> bool:
    """Whether the agent whose turn it is should play now. The first time this is asked about a
    turn it starts the clock, and saying yes clears it for the next agent.

    Nothing waits on the server: the turn is taken by the first request after it falls due, and
    `agent_wait` tells each person's page when to ask."""
    now: float = time.time()
    if doc.get("agent_due") is None:
        doc["agent_due"] = now + AGENT_TURN_SECONDS
    if now < doc["agent_due"]:
        return False
    doc["agent_due"] = None
    return True


def agent_wait(doc: Doc) -> Doc:
    """How many seconds until an agent plays or a turn runs out of time, as part of an answer.
    Empty if neither is about to happen."""
    due: list[float] = [at for at in (doc.get("agent_due"), doc.get("turn_ends")) if at is not None]
    return {"agent_in": round(max(0.0, min(due) - time.time()), 2)} if due else {}


def start_clock(doc: Doc, seconds: int) -> None:
    """Limit how long a turn may take. 0 is as long as they like. As with the agents, nothing
    waits on the server: the first request after the time is up passes the turn on."""
    doc["turn_ends"] = time.time() + seconds if seconds else None


def out_of_time(doc: Doc) -> bool:
    return doc["turn_ends"] is not None and time.time() >= doc["turn_ends"]


def time_left(doc: Doc) -> float | None:
    ends: float | None = doc["turn_ends"]
    return None if ends is None else round(max(0.0, ends - time.time()), 2)


def lobby_view(doc: Doc, person: int, min_players: int, max_players: int) -> Doc:
    return {
        "id": doc["id"],
        "kind": doc.get("kind", "stopbus"),
        "version": doc["version"],
        "phase": "lobby",
        "you": person,
        "host": person == HOST,
        "people": [info["name"] for info in doc["people"]],
        "bots": doc["bots"],
        "max_players": max_players,
        "min_players": min_players,
        "join": doc["join"],
    }
