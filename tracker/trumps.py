"""Trumps (knockout whist) for two to seven players, any mix of people and agents.

Seven hands are dealt: seven cards each, then one fewer every hand. Whoever takes no trick in a
hand is knocked out; whoever wins the single trick of the last hand wins the game.

House rules in force:

- Trumps for the first hand are the suit of the card turned up after the deal. After that, the
  player who took most tricks chooses, having looked at their new cards. Players tied for most
  tricks cut the pack, ace high, and the lowest card chooses.
- Trumps may be led at any time.
- A dog's chance: a player who takes no trick gets one card in the next hand, to play on a trick
  of their choosing, as long as that next hand is of 5 cards or more. Each player gets this once.
  Winning a trick with it puts them back in the game.
- A blind dog's chance: a player whose dog's chance fails gets one more card in the hand after,
  which they may not look at. This reaches down to the 4-card hand, and only for a player whose
  dog's chance was on the 5-card hand.

Cards are written as rank then suit letter, e.g. "10S" or "AH". Like every game on the site, a
game is one JSON document that is loaded, changed by one action, and saved.
"""

import random
from collections.abc import Callable
from itertools import zip_longest
from typing import Any

import rooms
from rooms import HOST, Doc, GameError

KIND: str = "trumps"
MIN_PLAYERS: int = 2
MAX_PLAYERS: int = 7

FIRST_HAND_SIZE: int = 7
# The smallest hand on which a dog's chance, and then a blind dog's chance, may be taken
DOG_MIN_HAND_SIZE: int = 5
BLIND_MIN_HAND_SIZE: int = 4
MAX_RECORDED_DECISIONS: int = 600
MAX_STEPS_PER_REQUEST: int = 2000

SUIT_LETTERS: str = "SHDC"
RED: str = "HD"
RANK_ORDER: tuple[str, ...] = ("2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A")
STRENGTH: dict[str, int] = {rank: value for value, rank in enumerate(RANK_ORDER, start=2)}

IN, DOG, BLIND, OUT = "in", "dog", "blind", "out"


def suit(card: str) -> str:
    return card[-1]


def strength(card: str) -> int:
    """How high a card ranks within its suit. Aces are high."""
    return STRENGTH[card[:-1]]


def full_pack() -> list[str]:
    return [rank + letter for letter in SUIT_LETTERS for rank in RANK_ORDER]


def red_and_black(suits: list[str]) -> list[str]:
    """Take suits of each colour in turn, so that no two of the same colour are together if that
    can be helped. Otherwise they stay in the order given."""
    first: list[str] = [letter for letter in suits if (letter in RED) == (suits[0] in RED)]
    second: list[str] = [letter for letter in suits if letter not in first]
    if len(second) > len(first):
        first, second = second, first
    return [letter for pair in zip_longest(first, second) for letter in pair if letter]


def suit_order(hand: list[str], rank: Callable[[str], int]) -> list[str]:
    """The suits in a hand, red and black in turn. Each colour starts with whichever suit has the
    higher top card, and the hand starts with the colour that has the highest of all, unless there
    are more suits of the other. Suits that tie stay in the order they were dealt, so either can
    come first."""
    highest: dict[str, int] = {}
    for card in hand:
        highest[suit(card)] = max(rank(card), highest.get(suit(card), 0))
    return red_and_black(sorted(highest, key=lambda letter: -highest[letter]))


def sort_hand(hand: list[str]) -> list[str]:
    suits: list[str] = suit_order(hand, strength)
    return sorted(hand, key=lambda card: (suits.index(suit(card)), -strength(card)))


def without(hand: list[str], card: str) -> list[str]:
    """A hand after playing a card. The suits stay where they are, unless running out of one has
    left two of the same colour together."""
    left: list[str] = [other for other in hand if other != card]
    suits: list[str] = red_and_black(list(dict.fromkeys(suit(other) for other in left)))
    return sorted(left, key=lambda other: suits.index(suit(other)))


# --- starting ---


def new_game(settings: Doc) -> Doc:
    """A new waiting room for a game of Trumps."""
    doc: Doc = rooms.new_room(KIND, settings.get("name"), settings.get("bots", 2), MAX_PLAYERS)
    return doc | {
        "status": [],
        "used_dog": [],
        "hands_in": [],
        "hand_size": FIRST_HAND_SIZE,
        "hand_number": 0,
        "dealer": 0,
        "hands": [],
        "turn_up": None,
        "trumps": None,
        "chooser": None,
        "turn": None,
        "order": [],
        "index": 0,
        "trick": [],
        "held": [],
        "tricks_won": [],
        "tricks_played": 0,
        "last_trick": None,
        "summary": None,
        "winner": None,
    }


def upgrade(doc: Doc) -> None:
    """Games saved before hands were counted start counting from here."""
    doc.setdefault("hands_in", [0] * len(doc["seats"]))


def start(doc: Doc, person: int) -> None:
    """Seat everyone and deal the first hand. Asking twice deals once."""
    if doc["phase"] != "lobby":
        return
    rooms.seat_everyone(doc, person, MIN_PLAYERS)
    begin_game(doc)


def begin_game(doc: Doc) -> None:
    players: int = len(doc["seats"])
    doc["status"] = [IN] * players
    doc["used_dog"] = [False] * players
    # How many hands each player has been properly in, and not on a dog's chance
    doc["hands_in"] = [0] * players
    doc["hand_number"] = 0
    doc["dealer"] = random.randrange(players)
    doc["chooser"] = None
    doc["winner"] = None
    deal_hand(doc, FIRST_HAND_SIZE)
    run(doc)


# --- dealing ---


def clockwise_from(doc: Doc, seat: int) -> list[int]:
    """Every seat in play order, starting with the given one."""
    players: int = len(doc["seats"])
    return [(seat + step) % players for step in range(players)]


def deal_hand(doc: Doc, size: int) -> None:
    pack: list[str] = full_pack()
    random.shuffle(pack)

    doc["hand_size"] = size
    doc["hand_number"] += 1
    doc["hands"] = [[] for _ in doc["seats"]]
    for seat in clockwise_from(doc, doc["dealer"] + 1):
        if doc["status"][seat] == IN:
            doc["hands_in"][seat] += 1
            doc["hands"][seat] = sort_hand([pack.pop() for _ in range(size)])
        elif doc["status"][seat] in (DOG, BLIND):
            doc["hands"][seat] = [pack.pop()]

    doc["tricks_won"] = [0] * len(doc["seats"])
    doc["tricks_played"] = 0
    doc["last_trick"] = None
    doc["summary"] = None
    doc["trick"] = []
    doc["held"] = []

    if doc["chooser"] is None:
        # First hand: the next card off the pack shows trumps
        doc["turn_up"] = pack.pop()
        doc["trumps"] = suit(doc["turn_up"])
        start_play(doc)
    else:
        doc["turn_up"] = None
        doc["trumps"] = None
        doc["phase"] = "trumps"
        doc["turn"] = doc["chooser"]


def start_play(doc: Doc) -> None:
    doc["phase"] = "play"
    begin_trick(doc, doc["dealer"] + 1)


def begin_trick(doc: Doc, first: int) -> None:
    """Start a trick with everyone who holds a card, from the given seat round the table."""
    doc["order"] = [seat for seat in clockwise_from(doc, first) if doc["hands"][seat]]
    doc["index"] = 0
    doc["trick"] = []
    doc["held"] = []
    doc["turn"] = doc["order"][0]


# --- playing ---


def led_suit(doc: Doc) -> str | None:
    return suit(doc["trick"][0]["card"]) if doc["trick"] else None


def legal_cards(doc: Doc, seat: int) -> list[str]:
    """The cards a player may play now: they must follow the suit led if they can."""
    hand: list[str] = doc["hands"][seat]
    led: str | None = led_suit(doc)
    following: list[str] = [card for card in hand if suit(card) == led]
    return following or list(hand)


def beats(card: str, best: str, trumps: str | None) -> bool:
    """Whether a card played after `best` takes the trick from it."""
    if suit(card) == suit(best):
        return strength(card) > strength(best)
    return suit(card) == trumps


def winning_play(trick: list[Doc], trumps: str | None) -> Doc:
    best: Doc = trick[0]
    for play in trick[1:]:
        if beats(play["card"], best["card"], trumps):
            best = play
    return best


def next_to_play(doc: Doc) -> bool:
    """Move on after a player has played or held. Returns whether that ended the hand."""
    doc["index"] += 1
    if doc["index"] < len(doc["order"]):
        doc["turn"] = doc["order"][doc["index"]]
        return False

    winner: int = winning_play(doc["trick"], doc["trumps"])["seat"]
    doc["tricks_won"][winner] += 1
    doc["tricks_played"] += 1
    doc["last_trick"] = {"plays": doc["trick"], "held": doc["held"], "winner": winner}

    if doc["tricks_played"] == doc["hand_size"]:
        return True
    # The winner leads, unless that was a dog's chance: then the player on their left does
    begin_trick(doc, winner)
    return False


def step(doc: Doc) -> None:
    if next_to_play(doc):
        finish_hand(doc)


def play_card(doc: Doc, seat: int, card: str) -> None:
    doc["hands"][seat] = without(doc["hands"][seat], card)
    doc["trick"].append({"seat": seat, "card": card})
    step(doc)


def hold_card(doc: Doc, seat: int) -> None:
    doc["held"].append(seat)
    step(doc)


def cut_for_trumps(tied: list[int]) -> tuple[int, list[dict[str, str]]]:
    """Players tied for most tricks each cut a card. Ace is high and the lowest card chooses.
    Equal lowest cards cut again."""
    rounds: list[dict[str, str]] = []
    while True:
        pack: list[str] = full_pack()
        random.shuffle(pack)
        cut: dict[int, str] = {seat: pack.pop() for seat in tied}
        rounds.append({str(seat): card for seat, card in cut.items()})
        lowest: int = min(strength(card) for card in cut.values())
        tied = [seat for seat in tied if strength(cut[seat]) == lowest]
        if len(tied) == 1 or len(rounds) >= 20:
            return tied[0], rounds


def finish_hand(doc: Doc) -> None:
    size: int = doc["hand_size"]
    next_size: int = size - 1
    before: list[str] = list(doc["status"])

    for seat, was in enumerate(before):
        if was == OUT:
            continue
        if doc["tricks_won"][seat] > 0:
            doc["status"][seat] = IN
        elif was == IN:
            if not doc["used_dog"][seat] and next_size >= DOG_MIN_HAND_SIZE:
                doc["status"][seat] = DOG
                doc["used_dog"][seat] = True
            else:
                doc["status"][seat] = OUT
        elif was == DOG:
            doc["status"][seat] = BLIND if next_size >= BLIND_MIN_HAND_SIZE else OUT
        else:
            doc["status"][seat] = OUT

    most: int = max(doc["tricks_won"])
    leaders: list[int] = [seat for seat, won in enumerate(doc["tricks_won"]) if won == most]
    alive: list[int] = [seat for seat, status in enumerate(doc["status"]) if status != OUT]

    doc["summary"] = {
        "hand_size": size,
        "tricks": list(doc["tricks_won"]),
        "before": before,
        "after": list(doc["status"]),
        "leaders": leaders,
        "cut": [],
    }
    doc["turn"] = None

    if size == 1 or len(alive) == 1:
        # The single trick of the last hand decides the game; so does being the only one left
        doc["winner"] = leaders[0] if size == 1 else alive[0]
        doc["phase"] = "game_over"
        doc["games_played"] += 1
        return

    if len(leaders) == 1:
        doc["chooser"] = leaders[0]
    else:
        doc["chooser"], doc["summary"]["cut"] = cut_for_trumps(leaders)
    doc["summary"]["chooser"] = doc["chooser"]
    doc["phase"] = "hand_over"


def deal_next(doc: Doc) -> None:
    alive: list[int] = [
        seat for seat in clockwise_from(doc, doc["dealer"] + 1) if doc["status"][seat] != OUT
    ]
    doc["dealer"] = alive[0]
    deal_hand(doc, doc["hand_size"] - 1)


# --- the agent that plays the agent seats ---


def agent_trumps(hand: list[str]) -> str:
    """Choose the longest suit, and the stronger of two equally long ones."""
    return max(
        SUIT_LETTERS,
        key=lambda letter: (
            sum(1 for card in hand if suit(card) == letter),
            sum(strength(card) for card in hand if suit(card) == letter),
        ),
    )


def agent_play(doc: Doc, seat: int) -> str | None:
    """The card the agent would play now, or None to hold a dog's chance for a later trick."""
    hand: list[str] = doc["hands"][seat]
    trumps: str = doc["trumps"]
    trick: list[Doc] = doc["trick"]
    last_to_play: bool = doc["index"] == len(doc["order"]) - 1
    last_trick: bool = doc["tricks_played"] == doc["hand_size"] - 1
    best: str | None = winning_play(trick, trumps)["card"] if trick else None

    if doc["status"][seat] == BLIND:
        # It cannot see the card, so it waits for the last trick
        return hand[0] if last_trick else None

    if doc["status"][seat] == DOG:
        card: str = hand[0]
        if last_trick:
            return card
        if best is None:
            return card if (suit(card) == trumps and strength(card) == STRENGTH["A"]) else None
        sure: bool = last_to_play or (suit(card) == trumps and strength(card) >= STRENGTH["Q"])
        return card if beats(card, best, trumps) and sure else None

    legal: list[str] = legal_cards(doc, seat)
    if best is None:
        plain: list[str] = [card for card in legal if suit(card) != trumps]
        if not plain:
            return max(legal, key=strength)
        aces: list[str] = [card for card in plain if strength(card) == STRENGTH["A"]]
        if aces:
            return aces[0]
        # Otherwise give little away: the lowest card of the longest side suit
        longest: str = max(
            SUIT_LETTERS, key=lambda letter: sum(1 for card in plain if suit(card) == letter)
        )
        return min((card for card in plain if suit(card) == longest), key=strength)

    winners: list[str] = [card for card in legal if beats(card, best, trumps)]
    following: bool = suit(legal[0]) == led_suit(doc)
    if following:
        if not winners:
            return min(legal, key=strength)
        if last_to_play:
            return min(winners, key=strength)
        top: str = max(winners, key=strength)
        return top if strength(top) >= STRENGTH["Q"] else min(legal, key=strength)

    if winners:
        return min(winners, key=strength)  # Ruff with the lowest trump that wins
    plain = [card for card in legal if suit(card) != trumps]
    return min(plain or legal, key=strength)


def run(doc: Doc) -> None:
    """Let the agents that are due act, until a person is needed. If no person is left in, there
    is nobody to wait for, so play to the end."""
    for _ in range(MAX_STEPS_PER_REQUEST):
        people_left: bool = any(
            info["kind"] == "human" and doc["status"][seat] != OUT
            for seat, info in enumerate(doc["seats"])
        )
        if doc["phase"] == "hand_over" and not people_left:
            deal_next(doc)
            continue
        if doc["phase"] not in ("trumps", "play"):
            return

        seat: int = doc["turn"]
        if doc["seats"][seat]["kind"] != "bot":
            return
        if people_left and not rooms.agent_ready(doc):
            return

        if doc["phase"] == "trumps":
            doc["trumps"] = agent_trumps(doc["hands"][seat])
            start_play(doc)
            continue

        card: str | None = agent_play(doc, seat)
        if card is None:
            hold_card(doc, seat)
        else:
            play_card(doc, seat, card)

    raise GameError("The agents did not finish their turns")


# --- what people do ---


def record_decision(doc: Doc, seat: int, kind: str, choice: Any, agent: Any) -> None:
    """Keep what a person chose beside what the agent would have done, for calibration."""
    if doc["decisions"] + len(doc["record"]) >= MAX_RECORDED_DECISIONS:
        return
    blind: bool = doc["status"][seat] == BLIND
    doc["record"].append(
        {
            "game": doc["games_played"] + 1,
            "hand_number": doc["hand_number"],
            "hand_size": doc["hand_size"],
            "seat": seat,
            "status": doc["status"][seat],
            "type": kind,
            "hand": None if blind else list(doc["hands"][seat]),
            "trumps": doc["trumps"],
            "trick": [dict(play) for play in doc["trick"]],
            "tricks_won": list(doc["tricks_won"]),
            "choice": choice,
            "agent": agent,
        }
    )


def act(doc: Doc, person: int, action: object) -> None:
    """Apply one action by a person, then let the agents play on."""
    if not isinstance(action, dict):
        raise GameError("Expected an action")
    if doc["phase"] not in ("trumps", "play"):
        raise GameError("There is no hand in play")

    seat: int = doc["people"][person]["seat"]
    if doc["turn"] != seat:
        raise GameError("It is not your turn")

    kind: object = action.get("type")
    hand: list[str] = doc["hands"][seat]

    if doc["phase"] == "trumps":
        chosen: object = action.get("suit")
        if kind != "trumps" or not isinstance(chosen, str) or chosen not in SUIT_LETTERS:
            raise GameError("Choose a suit for trumps")
        record_decision(doc, seat, "trumps", chosen, agent_trumps(hand))
        doc["trumps"] = chosen
        start_play(doc)

    elif kind == "hold":
        if doc["status"][seat] not in (DOG, BLIND):
            raise GameError("You have to play a card")
        record_decision(doc, seat, "play", None, agent_play(doc, seat))
        hold_card(doc, seat)

    elif kind == "play":
        if doc["status"][seat] == BLIND:
            card: object = hand[0]  # They cannot name a card they have not seen
        else:
            card = action.get("card")
            if not isinstance(card, str) or card not in hand:
                raise GameError("That card is not in your hand")
            if card not in legal_cards(doc, seat):
                raise GameError("You have to follow suit")
        record_decision(doc, seat, "play", card, agent_play(doc, seat))
        play_card(doc, seat, str(card))

    else:
        raise GameError("Play a card")

    run(doc)


def advance(doc: Doc, request: Doc) -> None:
    """Deal the next hand. Anyone can ask; asking twice deals once."""
    if doc["phase"] != "hand_over" or request.get("hand_number") != doc["hand_number"]:
        return
    deal_next(doc)
    run(doc)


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
    in_play: bool = doc["phase"] in ("trumps", "play")
    my_turn: bool = in_play and doc["turn"] == seat
    status: str = doc["status"][seat]
    blind: bool = status == BLIND and bool(doc["hands"][seat])

    return {
        "id": doc["id"],
        "kind": KIND,
        "version": doc["version"],
        "you": seat,
        "host": person == HOST,
        "phase": doc["phase"],
        "hand_size": doc["hand_size"],
        "hand_number": doc["hand_number"],
        "games_played": doc["games_played"],
        "dealer": doc["dealer"],
        "trumps": doc["trumps"],
        "turn_up": doc["turn_up"],
        "chooser": doc["chooser"],
        "turn": doc["turn"] if in_play else None,
        "seats": [
            {
                "name": info["name"],
                "kind": info["kind"],
                "status": doc["status"][index],
                "cards": len(doc["hands"][index]),
                "tricks": doc["tricks_won"][index],
            }
            for index, info in enumerate(doc["seats"])
        ],
        "trick": doc["trick"] if doc["phase"] == "play" else [],
        "held": doc["held"] if doc["phase"] == "play" else [],
        "last_trick": doc["last_trick"],
        # A blind dog's chance is a card its holder may not look at
        "hand": [] if blind else list(doc["hands"][seat]),
        "blind": blind,
        "legal": legal_cards(doc, seat) if my_turn and doc["phase"] == "play" and not blind else [],
        "can_hold": my_turn and doc["phase"] == "play" and status in (DOG, BLIND),
        "summary": doc["summary"],
        "winner": doc["winner"],
    }
