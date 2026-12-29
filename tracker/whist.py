"""German whist for two players: two people, or one person and an agent.

House rules in force:

- Each player gets 13 cards. The other 26 are the pile, with its top card face up. The suit of the
  first face-up card is trumps for the whole game.
- In the first 13 tricks the winner takes the face-up card and the loser takes the next one,
  which only they see. Then another card is turned up.
- The last 13 tricks are played with the hands that leaves.
- Players must follow suit if they can. Whoever wins a trick leads to the next.
- The host chooses which tricks count: the last 13, or all 26. Most of those wins the game, and 13
  each is a draw. A game is a single deal, and the lead changes hands for the next one.

Players have to remember what has gone, as they would at a table. `view` only has what is in sight
now, and never says what anyone took from the pile. The host chooses how good the agent is, which
is mostly how much it remembers.

Cards are written as rank then suit letter, e.g. "10S" or "AH". Like every game on the site, a
game is one JSON document that is loaded, changed by one action, and saved.
"""

import random

import rooms
import whist_agent
from rooms import HOST, Doc, GameError
from trumps import full_pack, legal_cards, sort_hand, suit, winning_play, without

KIND: str = "whist"
MIN_PLAYERS: int = 2
MAX_PLAYERS: int = 2

HAND_SIZE: int = 13
ALL_TRICKS: int = 26
# How many tricks can count: the last 13, or all of them
COUNTS: tuple[int, ...] = (HAND_SIZE, ALL_TRICKS)
# How good the agent is, from 1 up to the best
BEST_LEVEL: int = len(whist_agent.LEVELS)
USUAL_LEVEL: int = 3
MAX_RECORDED_DECISIONS: int = 600
MAX_STEPS_PER_REQUEST: int = 2000


# --- starting ---


def new_game(settings: Doc) -> Doc:
    """A new waiting room for a game of German whist."""
    count: object = settings.get("count", ALL_TRICKS)
    if not isinstance(count, int) or count not in COUNTS:
        raise GameError("Either the last 13 tricks count, or all 26")
    level: int = check_level(settings.get("level", USUAL_LEVEL))
    doc: Doc = rooms.new_room(KIND, settings.get("name"), settings.get("bots", 1), MAX_PLAYERS)
    return doc | {
        "count": count,
        "level": level,
        "trumps": None,
        "hands": [],
        # The pile is drawn from the end, so its last card is the one face up
        "pile": [],
        "first": None,
        "turn": None,
        "trick": [],
        # The trick that has just finished, which stays on the table until the next one starts
        "last_trick": None,
        # The card each player has just taken from the pile, until they play again
        "drawn": [],
        # The same card, but until they take another
        "picked_up": [None, None],
        "tricks_played": 0,
        # Tricks won, of those that count
        "tricks": [],
        # Every finished trick: who led, the two cards, and the face-up card they played for
        "history": [],
        "winners": [],
    }


def check_level(level: object) -> int:
    if type(level) is not int or not 1 <= level <= BEST_LEVEL:
        raise GameError(f"The difficulty goes from 1 to {BEST_LEVEL}")
    return level


def set_level(doc: Doc, person: int, level: object) -> None:
    """Change how good the agent is, from the waiting room."""
    if doc["phase"] != "lobby":
        raise GameError("That game has already started")
    if person != HOST:
        raise GameError("Only the host can change the agents")
    doc["level"] = check_level(level)


def upgrade(doc: Doc) -> None:
    """Games saved when every agent was the best one carry on that way."""
    doc.setdefault("level", BEST_LEVEL)
    doc.setdefault("picked_up", list(doc["drawn"]) or [None, None])


def start(doc: Doc, person: int) -> None:
    """Seat both players and deal. Asking twice deals once."""
    if doc["phase"] != "lobby":
        return
    rooms.seat_everyone(doc, person, MIN_PLAYERS)
    begin_game(doc)


def begin_game(doc: Doc) -> None:
    pack: list[str] = full_pack()
    random.shuffle(pack)
    doc["hands"] = [sort_hand([pack.pop() for _ in range(HAND_SIZE)]) for _ in range(2)]
    doc["pile"] = pack
    doc["trumps"] = suit(pack[-1])
    # Somebody leads to the first game by chance, and after that they take turns
    doc["first"] = random.randrange(2) if doc["first"] is None else 1 - doc["first"]
    doc["turn"] = doc["first"]
    doc["trick"] = []
    doc["last_trick"] = None
    doc["drawn"] = [None, None]
    doc["picked_up"] = [None, None]
    doc["tricks_played"] = 0
    doc["tricks"] = [0, 0]
    doc["history"] = []
    doc["winners"] = []
    doc["phase"] = "play"
    run(doc)


# --- playing ---


def play_card(doc: Doc, seat: int, card: str) -> None:
    doc["hands"][seat] = without(doc["hands"][seat], card)
    doc["drawn"][seat] = None
    doc["trick"].append({"seat": seat, "card": card})
    if len(doc["trick"]) == 1:
        doc["turn"] = 1 - seat
    else:
        finish_trick(doc)


def finish_trick(doc: Doc) -> None:
    """Give the trick to its winner, who leads next. If there is a pile, both players draw."""
    trick: list[Doc] = doc["trick"]
    winner: int = winning_play(trick, doc["trumps"])["seat"]
    up: str | None = doc["pile"][-1] if doc["pile"] else None
    doc["history"].append([trick[0]["seat"], trick[0]["card"], trick[1]["card"], up])
    doc["last_trick"] = {"plays": trick, "winner": winner}
    doc["trick"] = []
    doc["tricks_played"] += 1
    if doc["tricks_played"] > ALL_TRICKS - doc["count"]:
        doc["tricks"][winner] += 1

    if doc["pile"]:
        for seat in (winner, 1 - winner):
            doc["drawn"][seat] = doc["picked_up"][seat] = doc["pile"].pop()
            doc["hands"][seat] = sort_hand([*doc["hands"][seat], doc["drawn"][seat]])
    doc["turn"] = winner
    if not doc["hands"][winner]:
        finish_game(doc)


def finish_game(doc: Doc) -> None:
    most: int = max(doc["tricks"])
    doc["winners"] = [seat for seat, won in enumerate(doc["tricks"]) if won == most]
    doc["turn"] = None
    doc["phase"] = "game_over"
    doc["games_played"] += 1


# --- the agent that plays the agent seat ---


def seen_by(doc: Doc, seat: int) -> whist_agent.Seen:
    """Everything that has been in sight for a player: their own hand, the cards that have been
    played, and the face-up cards that each player took."""
    return whist_agent.Seen(
        seat=seat,
        hand=list(doc["hands"][seat]),
        led=doc["trick"][0]["card"] if doc["trick"] else None,
        up=doc["pile"][-1] if doc["pile"] else None,
        trumps=doc["trumps"],
        history=[tuple(trick) for trick in doc["history"]],
        count=doc["count"],
    )


def agent_play(doc: Doc, seat: int, level: int) -> str:
    """The card an agent would play, at a level from 1 up to `BEST_LEVEL`."""
    legal: list[str] = legal_cards(doc, seat)
    if len(legal) == 1:
        return legal[0]
    return whist_agent.choose(seen_by(doc, seat), legal, whist_agent.LEVELS[level - 1])


def run(doc: Doc) -> None:
    """Let the agent play when it is due, until a person is needed or the game ends."""
    for _ in range(MAX_STEPS_PER_REQUEST):
        if doc["phase"] != "play":
            return
        seat: int = doc["turn"]
        if doc["seats"][seat]["kind"] != "bot" or not rooms.agent_ready(doc):
            return
        play_card(doc, seat, agent_play(doc, seat, doc["level"]))

    raise GameError("The agent did not finish its turns")


# --- what people do ---


def record_decision(doc: Doc, seat: int, legal: list[str], choice: str) -> None:
    """Keep what a person chose beside what the best agent would have done, for calibration. A
    turn with only one possible card is not a decision."""
    if len(legal) < 2 or doc["decisions"] + len(doc["record"]) >= MAX_RECORDED_DECISIONS:
        return
    doc["record"].append(
        {
            "game": doc["games_played"] + 1,
            "seat": seat,
            "type": "play",
            "trick_number": doc["tricks_played"] + 1,
            "count": doc["count"],
            "hand": list(doc["hands"][seat]),
            "trumps": doc["trumps"],
            "trick": [dict(play) for play in doc["trick"]],
            "up": doc["pile"][-1] if doc["pile"] else None,
            "tricks": list(doc["tricks"]),
            "choice": choice,
            "agent": agent_play(doc, seat, BEST_LEVEL),
        }
    )


def act(doc: Doc, person: int, action: object) -> None:
    """Apply one action by a person, then let the agent play on."""
    if not isinstance(action, dict):
        raise GameError("Expected an action")
    if doc["phase"] != "play":
        raise GameError("There is no game in play")

    seat: int = doc["people"][person]["seat"]
    if doc["turn"] != seat:
        raise GameError("It is not your turn")

    card: object = action.get("card")
    if action.get("type") != "play":
        raise GameError("Play a card")
    if not isinstance(card, str) or card not in doc["hands"][seat]:
        raise GameError("That card is not in your hand")
    legal: list[str] = legal_cards(doc, seat)
    if card not in legal:
        raise GameError("You have to follow suit")

    record_decision(doc, seat, legal, card)
    play_card(doc, seat, card)
    run(doc)


def advance(doc: Doc, request: Doc) -> None:
    """Nothing to move on to: a game of German whist is a single deal."""


def play_again(doc: Doc, games_played: object) -> None:
    """Start a fresh game with the same players. Asking twice starts one game."""
    if doc["phase"] != "game_over" or games_played != doc["games_played"]:
        return
    begin_game(doc)


# --- what one person is allowed to see ---


def missed_trick(doc: Doc, seat: int) -> Doc | None:
    """The trick before this one, if the other player ended it and has led again already. This
    player's phone may not have asked in between, so its page shows them how that trick ended
    before it shows them the new card."""
    trick, last = doc["trick"], doc["last_trick"]
    if len(trick) == 1 and trick[0]["seat"] != seat and last and last["plays"][0]["seat"] == seat:
        return last
    return None


def view(doc: Doc, person: int) -> Doc:
    if doc["phase"] == "lobby":
        room: Doc = rooms.lobby_view(doc, person, MIN_PLAYERS, MAX_PLAYERS)
        return room | {"level": doc["level"]}

    seat: int = doc["people"][person]["seat"]
    my_turn: bool = doc["phase"] == "play" and doc["turn"] == seat
    # A finished trick is still on the table if nobody has led since
    finished: Doc | None = None if doc["trick"] else doc["last_trick"]
    counting: bool = doc["tricks_played"] >= ALL_TRICKS - doc["count"]

    return {
        "id": doc["id"],
        "kind": KIND,
        "version": doc["version"],
        "you": seat,
        "host": person == HOST,
        "phase": doc["phase"],
        "games_played": doc["games_played"],
        "count": doc["count"],
        "trumps": doc["trumps"],
        "turn": doc["turn"],
        "seats": [
            {
                "name": info["name"],
                "kind": info["kind"],
                # None until tricks start to count
                "tricks": doc["tricks"][index] if counting else None,
            }
            for index, info in enumerate(doc["seats"])
        ],
        "pile": len(doc["pile"]),
        "up": doc["pile"][-1] if doc["pile"] else None,
        "trick": finished["plays"] if finished else doc["trick"],
        "taken_by": finished["winner"] if finished else None,
        "tricks_played": doc["tricks_played"],
        "missed": missed_trick(doc, seat),
        "hand": list(doc["hands"][seat]),
        "drawn": doc["drawn"][seat],
        # The last ones stay in sight for the first trick after the pile has gone
        "picked_up": doc["picked_up"][seat] if doc["tricks_played"] <= HAND_SIZE else None,
        "legal": legal_cards(doc, seat) if my_turn else [],
        "winners": doc["winners"],
    }
