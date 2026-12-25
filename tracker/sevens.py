"""Sevens for two to eight players, any mix of people and agents.

Each suit is built up and down from its 7, and the first player to run out of cards wins.

House rules in force:

- The pack is dealt evenly and the remainder makes an extra pile, face down. If it would divide
  exactly, everyone gets one card fewer and those cards make the pile instead.
- Whoever holds the 7 of diamonds starts by playing it. If it falls in the extra pile, everyone
  draws a card in turn, from the dealer's left, until somebody finds it. They play it at once.
  Play then goes clockwise.
- A card can be played if it is a 7, or if it carries on a suit from either end. Aces are low.
- A player who can play has to. A player who cannot must knock, and takes a card from the extra
  pile if there is one. That ends their turn, even if the new card would fit.

Cards are written as rank then suit letter, e.g. "10S" or "AH". Like every game on the site, a
game is one JSON document that is loaded, changed by one action, and saved.
"""

import random

import rooms
from rooms import HOST, Doc, GameError
from trumps import SUIT_LETTERS, full_pack, suit, suit_order, without

KIND: str = "sevens"
MIN_PLAYERS: int = 2
MAX_PLAYERS: int = 8

MAX_RECORDED_DECISIONS: int = 600
MAX_STEPS_PER_REQUEST: int = 2000

RANK_ORDER: tuple[str, ...] = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
VALUES: dict[str, int] = {rank: value for value, rank in enumerate(RANK_ORDER, start=1)}
LOWEST, SEVEN, HIGHEST = 1, 7, 13
OPENING_CARD: str = "7D"

# The lowest and highest card played in each suit, or None before its 7 is down
type Board = dict[str, list[int] | None]


def value(card: str) -> int:
    """Where a card comes in its suit. Aces are low."""
    return VALUES[card[:-1]]


def card_at(letter: str, place: int) -> str:
    return RANK_ORDER[place - 1] + letter


def sort_hand(hand: list[str]) -> list[str]:
    suits: list[str] = suit_order(hand, value)
    return sorted(hand, key=lambda card: (suits.index(suit(card)), value(card)))


# --- starting ---


def new_game(settings: Doc) -> Doc:
    """A new waiting room for a game of Sevens."""
    doc: Doc = rooms.new_room(KIND, settings.get("name"), settings.get("bots", 2), MAX_PLAYERS)
    return doc | {
        "hands": [],
        "pile": [],
        "board": {},
        "dealer": 0,
        "turn": None,
        "moves": [],
        "drawn": [],
        "knocks": [],
        "winner": None,
    }


def upgrade(doc: Doc) -> None:
    """Games saved before knocks were counted start counting from here."""
    doc.setdefault("knocks", [0] * len(doc["seats"]))


def start(doc: Doc, person: int) -> None:
    """Seat everyone and deal. Asking twice deals once."""
    if doc["phase"] != "lobby":
        return
    rooms.seat_everyone(doc, person, MIN_PLAYERS)
    begin_game(doc)


def deal(players: int) -> tuple[list[list[str]], list[str]]:
    """Every player's hand, and the extra pile, which always has at least one card."""
    pack: list[str] = full_pack()
    random.shuffle(pack)
    size: int = (len(pack) - 1) // players
    hands = [sort_hand(pack[size * seat : size * (seat + 1)]) for seat in range(players)]
    return hands, pack[size * players :]


def seeking(doc: Doc) -> bool:
    """Whether the card that starts the game is still in the extra pile. Everyone can tell,
    because nobody has played it."""
    return OPENING_CARD in doc["pile"]


def begin_game(doc: Doc) -> None:
    players: int = len(doc["seats"])
    doc["hands"], doc["pile"] = deal(players)
    doc["board"] = dict.fromkeys(SUIT_LETTERS)
    doc["dealer"] = random.randrange(players)
    if seeking(doc):
        doc["turn"] = (doc["dealer"] + 1) % players
    else:
        doc["turn"] = next(seat for seat, hand in enumerate(doc["hands"]) if OPENING_CARD in hand)
    # What each player did on their latest turn, which everyone saw...
    doc["moves"] = [None] * players
    # ...and the card they took if they knocked, which only they may see
    doc["drawn"] = [None] * players
    # How often each player has knocked. Looking for the card that starts the game is not a knock
    doc["knocks"] = [0] * players
    doc["winner"] = None
    doc["phase"] = "play"
    run(doc)


# --- playing ---


def open_places(board: Board) -> list[str]:
    """The cards that would fit on the board now, whoever holds them."""
    if not any(board.values()):
        return [OPENING_CARD]
    places: list[str] = []
    for letter, ends in board.items():
        if ends is None:
            places.append(card_at(letter, SEVEN))
            continue
        low, high = ends
        if low > LOWEST:
            places.append(card_at(letter, low - 1))
        if high < HIGHEST:
            places.append(card_at(letter, high + 1))
    return places


def legal_cards(doc: Doc, seat: int) -> list[str]:
    """The cards a player could play now. With none, they have to knock."""
    places: list[str] = open_places(doc["board"])
    return [card for card in doc["hands"][seat] if card in places]


def next_turn(doc: Doc) -> None:
    doc["turn"] = (doc["turn"] + 1) % len(doc["seats"])


def play_card(doc: Doc, seat: int, card: str) -> None:
    letter, place = suit(card), value(card)
    low, high = doc["board"][letter] or (place, place)
    doc["board"][letter] = [min(low, place), max(high, place)]
    doc["hands"][seat] = without(doc["hands"][seat], card)
    doc["moves"][seat] = {"type": "play", "card": card}
    doc["drawn"][seat] = None

    if doc["hands"][seat]:
        next_turn(doc)
    else:
        doc["winner"] = seat
        doc["turn"] = None
        doc["phase"] = "game_over"
        doc["games_played"] += 1


def knock(doc: Doc, seat: int) -> None:
    """Take a card from the extra pile, if there is one, and end the turn. Whoever finds the card
    that starts the game keeps the turn, to play it."""
    looking: bool = seeking(doc)
    taken: str | None = doc["pile"].pop() if doc["pile"] else None
    if taken:
        doc["hands"][seat] = sort_hand([*doc["hands"][seat], taken])
    doc["moves"][seat] = {"type": "draw" if looking else "knock", "took": taken is not None}
    doc["knocks"][seat] += not looking
    doc["drawn"][seat] = taken
    if taken != OPENING_CARD:
        next_turn(doc)


# --- the agent that plays the agent seats ---


def agent_play(hand: list[str], legal: list[str]) -> str:
    """The card the agent would play, knowing only its own hand and what fits on the board.

    A card that fits goes on fitting until it is played, because nobody else holds it. So the
    agent first plays whatever leads to its own cards further out, and holds on to the cards
    that would only make room for other players.
    """

    def usefulness(card: str) -> int:
        letter, place = suit(card), value(card)
        ways: list[range] = []  # The places this card leads to, nearest first. A 7 leads both ways
        if place <= SEVEN:
            ways.append(range(place - 1, LOWEST - 1, -1))
        if place >= SEVEN:
            ways.append(range(place + 1, HIGHEST + 1))

        score: int = 0
        for way in ways:
            mine: list[int] = [
                away for away, p in enumerate(way, start=1) if card_at(letter, p) in hand
            ]
            score += sum(mine) if mine else -len(way)
        return score

    return max(legal, key=usefulness)


def run(doc: Doc) -> None:
    """Let the agents that are due act, until a person is needed or somebody wins."""
    for _ in range(MAX_STEPS_PER_REQUEST):
        if doc["phase"] != "play":
            return
        seat: int = doc["turn"]
        if doc["seats"][seat]["kind"] != "bot" or not rooms.agent_ready(doc):
            return
        legal: list[str] = legal_cards(doc, seat)
        if legal:
            play_card(doc, seat, agent_play(doc["hands"][seat], legal))
        else:
            knock(doc, seat)

    raise GameError("The agents did not finish their turns")


# --- what people do ---


def record_decision(doc: Doc, seat: int, legal: list[str], choice: str) -> None:
    """Keep what a person chose beside what the agent would have done, for calibration. A turn
    with only one possible move is not a decision."""
    if len(legal) < 2 or doc["decisions"] + len(doc["record"]) >= MAX_RECORDED_DECISIONS:
        return
    hand: list[str] = doc["hands"][seat]
    doc["record"].append(
        {
            "game": doc["games_played"] + 1,
            "seat": seat,
            "type": "play",
            "hand": list(hand),
            "board": dict(doc["board"]),
            "pile": len(doc["pile"]),
            "cards": [len(other) for other in doc["hands"]],
            "legal": legal,
            "choice": choice,
            "agent": agent_play(hand, legal),
        }
    )


def act(doc: Doc, person: int, action: object) -> None:
    """Apply one action by a person, then let the agents play on."""
    if not isinstance(action, dict):
        raise GameError("Expected an action")
    if doc["phase"] != "play":
        raise GameError("There is no game in play")

    seat: int = doc["people"][person]["seat"]
    if doc["turn"] != seat:
        raise GameError("It is not your turn")

    kind: object = action.get("type")
    legal: list[str] = legal_cards(doc, seat)

    if kind == "knock":
        if legal:
            raise GameError("You have a card you can play")
        knock(doc, seat)

    elif kind == "play":
        card: object = action.get("card")
        if not isinstance(card, str) or card not in doc["hands"][seat]:
            raise GameError("That card is not in your hand")
        if card not in legal:
            raise GameError("That card does not fit on the board yet")
        record_decision(doc, seat, legal, card)
        play_card(doc, seat, card)

    else:
        raise GameError("Play a card or knock")

    run(doc)


def advance(doc: Doc, request: Doc) -> None:
    """Nothing to move on to: a game of Sevens is a single deal."""


def play_again(doc: Doc, games_played: object) -> None:
    """Start a fresh game with the same players. Asking twice starts one game."""
    if doc["phase"] != "game_over" or games_played != doc["games_played"]:
        return
    begin_game(doc)


# --- what one person is allowed to see ---


def view(doc: Doc, person: int) -> Doc:
    if doc["phase"] == "lobby":
        return rooms.lobby_view(doc, person, MIN_PLAYERS, MAX_PLAYERS)

    seat: int = doc["people"][person]["seat"]
    my_turn: bool = doc["phase"] == "play" and doc["turn"] == seat
    legal: list[str] = legal_cards(doc, seat) if my_turn else []

    return {
        "id": doc["id"],
        "kind": KIND,
        "version": doc["version"],
        "you": seat,
        "host": person == HOST,
        "phase": doc["phase"],
        "games_played": doc["games_played"],
        "turn": doc["turn"],
        "seats": [
            {
                "name": info["name"],
                "kind": info["kind"],
                "cards": len(doc["hands"][index]),
                "last": doc["moves"][index],
            }
            for index, info in enumerate(doc["seats"])
        ],
        "board": doc["board"],
        "open": open_places(doc["board"]) if doc["phase"] == "play" else [],
        "pile": len(doc["pile"]),
        "hand": list(doc["hands"][seat]),
        "legal": legal,
        "can_knock": my_turn and not legal,
        "opening": not any(doc["board"].values()),
        "seeking": seeking(doc),
        "dealer": doc["dealer"],
        "drawn": doc["drawn"][seat],
        "winner": doc["winner"],
    }
