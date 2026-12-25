"""Blob (nomination whist) for three to seven players, any mix of people and agents.

Everyone bids how many tricks they will win, then tries to win exactly that many. The tricks
themselves are played as in `trumps.py`, which this is built on.

House rules in force, with the choices that whoever creates the game can make:

- There are 13 hands: 7 cards each, one fewer every hand down to 1, then back up to 7. The game
  can end after the hand of 1 instead.
- Trumps go round in order: hearts, clubs, diamonds, spades, then a hand with no trumps. They can
  be picked at random for each hand instead, and the hands with no trumps can be left out.
- Bidding starts on the dealer's left, and so does the play. The dealer bids last, and may not
  make the bids add up to the number of tricks. The deal moves one place clockwise every hand.
- Winning exactly what you bid costs nothing. Otherwise you get a blob for every trick you were
  out by, over or under. The fewest blobs wins, and a tie is shared.
- A hand of 4 is blind: you only see your cards once you have bid. So can a hand of 3 be, and
  either can be played open.
- The hand of 1 is on your head: you see everyone's card except your own.
- Nobody sees the running scores, except once: "scores on the doors", after the hand of 1, if
  there are more hands to come.

Cards are written as rank then suit letter, e.g. "10S" or "AH". Like every game on the site, a
game is one JSON document that is loaded, changed by one action, and saved.
"""

import json
import math
import random
from operator import mul
from pathlib import Path
from typing import Any

import rooms
from rooms import HOST, Doc, GameError
from trumps import (
    SUIT_LETTERS,
    beats,
    begin_trick,
    clockwise_from,
    full_pack,
    legal_cards,
    next_to_play,
    sort_hand,
    strength,
    suit,
    winning_play,
)

KIND: str = "blob"
MIN_PLAYERS: int = 3
MAX_PLAYERS: int = 7

HAND_SIZES: tuple[int, ...] = (7, 6, 5, 4, 3, 2, 1, 2, 3, 4, 5, 6, 7)
TRUMP_ORDER: tuple[str | None, ...] = ("H", "C", "D", "S", None)
# The hands that can be blind
BLIND_SIZES: tuple[int, ...] = (3, 4)
HEAD_SIZE: int = 1
# Scores on the doors comes after this many hands
SCORES_AFTER: int = HAND_SIZES.index(HEAD_SIZE) + 1
# The phases between one hand and the next
BETWEEN_HANDS: tuple[str, ...] = ("hand_over", "scores")

MAX_RECORDED_DECISIONS: int = 600
MAX_STEPS_PER_REQUEST: int = 2000


# --- starting ---


def new_game(settings: Doc) -> Doc:
    """A new waiting room for a game of Blob."""
    choices: Doc = {
        # Whether the hands go back up to 7 after the hand of 1
        "back_up": settings.get("back_up", True),
        # Whether trumps are picked at random for each hand, instead of going round in order
        "random_trumps": settings.get("random_trumps", False),
        # Whether some hands have no trumps
        "no_trumps": settings.get("no_trumps", True),
    }
    if not all(isinstance(choice, bool) for choice in choices.values()):
        raise GameError("Each choice about the hands must be true or false")
    blind: object = settings.get("blind", [4])
    if not isinstance(blind, list) or any(size not in BLIND_SIZES for size in blind):
        raise GameError("Only hands of 3 and 4 can be blind")

    doc: Doc = rooms.new_room(KIND, settings.get("name"), settings.get("bots", 2), MAX_PLAYERS)
    return doc | {
        **choices,
        # Which sizes of hand are blind
        "blind": [size for size in BLIND_SIZES if size in blind],
        "hand_number": 0,
        "hand_size": 0,
        "dealer": 0,
        "trumps": None,
        "hands": [],
        "bids": [],
        "turn": None,
        "order": [],
        "index": 0,
        "trick": [],
        "held": [],
        "played": [],
        "tricks_won": [],
        "tricks_played": 0,
        "last_trick": None,
        # Every finished hand: how many cards, what was trumps, and each player's bid and tricks
        "rounds": [],
        "winners": [],
        # How far out each player's judgement tends to be, if an agent plays the seat
        "errors": [],
    }


def upgrade(doc: Doc) -> None:
    """Nothing to bring up to date: there is only one saved shape so far."""


def start(doc: Doc, person: int) -> None:
    """Seat everyone and deal the first hand. Asking twice deals once."""
    if doc["phase"] != "lobby":
        return
    rooms.seat_everyone(doc, person, MIN_PLAYERS)
    begin_game(doc)


def begin_game(doc: Doc) -> None:
    if not doc["errors"]:  # The same agents stay for another game
        doc["errors"] = [agent_level(len(doc["seats"])) for _ in doc["seats"]]
    doc["hand_number"] = 0
    doc["rounds"] = []
    doc["winners"] = []
    doc["dealer"] = random.randrange(len(doc["seats"]))
    deal_hand(doc)
    run(doc)


def hand_sizes(doc: Doc) -> list[int]:
    """How many cards each hand of the game has."""
    return list(HAND_SIZES if doc["back_up"] else HAND_SIZES[:SCORES_AFTER])


def next_trumps(doc: Doc) -> str | None:
    """What is trumps in the hand about to be dealt."""
    choices: list[str | None] = [t for t in TRUMP_ORDER if t is not None or doc["no_trumps"]]
    if doc["random_trumps"]:
        return random.choice(choices)
    return choices[doc["hand_number"] % len(choices)]


def deal_hand(doc: Doc) -> None:
    players: int = len(doc["seats"])
    size: int = hand_sizes(doc)[doc["hand_number"]]
    pack: list[str] = full_pack()
    random.shuffle(pack)

    doc["trumps"] = next_trumps(doc)
    doc["hand_number"] += 1
    doc["hand_size"] = size
    doc["hands"] = [sort_hand([pack.pop() for _ in range(size)]) for _ in range(players)]
    doc["bids"] = [None] * players
    doc["tricks_won"] = [0] * players
    doc["tricks_played"] = 0
    doc["trick"] = []
    doc["played"] = []
    doc["last_trick"] = None
    doc["phase"] = "bid"
    doc["turn"] = (doc["dealer"] + 1) % players


# --- bidding ---


def blocked_bid(doc: Doc, seat: int) -> int | None:
    """The bid the dealer may not make, because every trick would then be spoken for."""
    if seat != doc["dealer"]:
        return None
    left: int = doc["hand_size"] - sum(bid for bid in doc["bids"] if bid is not None)
    return left if left >= 0 else None


def allowed_bids(doc: Doc, seat: int) -> list[int]:
    blocked: int | None = blocked_bid(doc, seat)
    return [bid for bid in range(doc["hand_size"] + 1) if bid != blocked]


def make_bid(doc: Doc, seat: int, bid: int) -> None:
    doc["bids"][seat] = bid
    if seat == doc["dealer"]:
        doc["phase"] = "play"
        begin_trick(doc, seat + 1)
    else:
        doc["turn"] = (seat + 1) % len(doc["seats"])


# --- playing ---


def play_card(doc: Doc, seat: int, card: str) -> None:
    doc["hands"][seat].remove(card)
    doc["trick"].append({"seat": seat, "card": card})
    doc["played"].append(card)
    if next_to_play(doc):
        finish_hand(doc)


def blobs(finished: Doc) -> list[int]:
    """What each player got for a finished hand: one blob for every trick they were out by."""
    return [abs(bid - won) for bid, won in zip(finished["bids"], finished["won"], strict=True)]


def total_blobs(doc: Doc) -> list[int]:
    totals: list[int] = [0] * len(doc["seats"])
    for finished in doc["rounds"]:
        totals = [total + new for total, new in zip(totals, blobs(finished), strict=True)]
    return totals


def finish_hand(doc: Doc) -> None:
    doc["rounds"].append(
        {
            "cards": doc["hand_size"],
            "trumps": doc["trumps"],
            "bids": list(doc["bids"]),
            "won": list(doc["tricks_won"]),
        }
    )
    doc["turn"] = None
    if doc["hand_number"] < len(hand_sizes(doc)):
        doc["phase"] = "hand_over"
        return

    totals: list[int] = total_blobs(doc)
    doc["winners"] = [seat for seat, total in enumerate(totals) if total == min(totals)]
    doc["phase"] = "game_over"
    doc["games_played"] += 1


# --- the agent that plays the agent seats ---

# These were set by playing agents against each other.
# What a card that would win if its suit were led is worth, not knowing whether it will be
SIDE_CARD_WORTH: float = 0.65
# The least a trump is worth, since it can also win a trick that starts in another suit
LOWEST_TRUMP_WORTH: float = 0.35
# How hard a rival fights for a trick, next to one who still needs tricks: one who has all they
# bid, and one who has yet to bid
CONTENT_RIVAL: float = 0.5
UNKNOWN_RIVAL: float = 0.8
# Ducking is easier than winning, so bid a little under what the hand is worth
BID_SHADE: float = 0.1
# How far the bids already made move the agent towards the tricks they leave for everyone else
TABLE_PULL: float = 0.2
# How far out an agent's judgement tends to be with a full hand, in blobs, by number of players:
# the sharpest agent, a typical one and the sloppiest. Every agent gets its own level when the
# game is created, on a bell curve around the typical one. The three average about 6, 8 and 10
# blobs a game, except that with 3 players even an agent that never misjudges averages about 7
JUDGEMENT_ERRORS: dict[int, tuple[float, float, float]] = {
    3: (0.0, 0.16, 0.5),
    4: (0.1, 0.45, 0.9),
    5: (0.33, 0.77, 1.2),
    6: (0.5, 1.0, 1.5),
    7: (0.68, 1.15, 1.7),
}

# How many standard deviations the sharpest and the sloppiest are from the typical agent. At 3,
# nearly nine agents in ten average between 7 and 9 blobs
BELL_CURVE_ENDS: float = 3

# Corrections to the agent's estimates, learned by `training/blob_train.py`
NETWORK_FILE: Path = Path(__file__).parent / "blob_net.json"
NETWORK: dict[str, Any] = json.loads(NETWORK_FILE.read_text(encoding="utf-8"))

# The strengths of the cards a player has not seen, by suit
type Unseen = dict[str, list[int]]


def unseen_cards(seen: list[str]) -> Unseen:
    unseen: Unseen = {letter: [] for letter in SUIT_LETTERS}
    for card in full_pack():
        if card not in seen:
            unseen[suit(card)].append(strength(card))
    return unseen


def win_chance(
    card: str, led: str, trumps: str | None, rivals: list[float], holding: int, unseen: Unseen
) -> float:
    """Roughly how likely a card is to stay ahead of the rivals still to play, given how hard each
    will fight for the trick and how many of the unseen cards each holds. The card must be of the
    suit led, or a trump."""
    total: int = sum(len(cards) for cards in unseen.values())
    if not rivals or not total:
        return 1.0
    lacks: float = 1 - min(1.0, holding / total)  # One rival not having one given card
    mine: int = strength(card)
    higher: float = lacks ** sum(1 for other in unseen[suit(card)] if other > mine)
    void: float = lacks ** len(unseen[led])
    if suit(card) != led:
        beaten: float = void * (1 - higher)
    else:
        beaten = 1 - higher
        if trumps is not None and led != trumps:
            beaten += void * (1 - lacks ** len(unseen[trumps]))
    return math.prod(1 - beaten * keen for keen in rivals)


def card_chances(
    hand: list[str], trumps: str | None, rivals: list[float], unseen: Unseen
) -> list[float]:
    """Roughly how likely each card of a hand is to win a trick some time."""
    chances: list[float] = []
    for card in hand:
        chance: float = win_chance(card, suit(card), trumps, rivals, len(hand), unseen)
        if suit(card) == trumps:
            chances.append(max(chance, LOWEST_TRUMP_WORTH))
        else:
            chances.append(SIDE_CARD_WORTH * chance)
    return chances


def trick_spread(chances: list[float]) -> list[float]:
    """How likely a hand is to win 0, 1, 2... tricks, if each card has its own chance."""
    spread: list[float] = [1.0]
    for chance in chances:
        lost: list[float] = [p * (1 - chance) for p in spread] + [0.0]
        won: list[float] = [0.0] + [p * chance for p in spread]
        spread = [a + b for a, b in zip(lost, won, strict=True)]
    return spread


def expected_blobs(target: float, spread: list[float]) -> float:
    return sum(p * abs(target - tricks) for tricks, p in enumerate(spread))


def keenness(doc: Doc, seat: int) -> float:
    """How hard a rival will fight for the next trick. When the bids come to more than the tricks
    most players are fighting for them, and when they come to less most are losing them."""
    bid: int | None = doc["bids"][seat]
    if bid is None:
        return UNKNOWN_RIVAL
    return 1.0 if bid > doc["tricks_won"][seat] else CONTENT_RIVAL


def head_chance(doc: Doc, seat: int) -> float:
    """The chance that a card its holder cannot see wins the hand of 1, given all the others."""
    order: list[int] = clockwise_from(doc, doc["dealer"] + 1)
    others: dict[int, str] = {other: doc["hands"][other][0] for other in order if other != seat}
    possible: list[str] = [card for card in full_pack() if card not in others.values()]
    wins: int = 0
    for mine in possible:
        trick: list[Doc] = [{"seat": s, "card": others.get(s, mine)} for s in order]
        wins += winning_play(trick, doc["trumps"])["seat"] == seat
    return wins / len(possible)


def shape(hand: list[str], chances: list[float], trumps: str | None) -> list[float]:
    """A hand in numbers, for the network."""
    suits: list[str] = [suit(card) for card in hand]
    return [
        len(hand),
        sum(chances),
        sum(p * (1 - p) for p in chances),
        suits.count(trumps) if trumps else 0,
        sum(p > 0.75 for p in chances),
        sum(p < 0.15 for p in chances),
        max(chances, default=0),
        min(chances, default=0),
        sum(letter not in suits for letter in SUIT_LETTERS if letter != trumps),
        trumps is None,
    ]


# What the agent makes of a choice: its own estimate of the blobs, and what the network looks at
type Option = tuple[float, list[float]]


def bid_options(doc: Doc, seat: int) -> dict[int, Option]:
    """Every bid, using only what a person in this seat could see."""
    size, players, trumps = doc["hand_size"], len(doc["seats"]), doc["trumps"]
    hand: list[str] = []
    if size == HEAD_SIZE:
        chances: list[float] = [head_chance(doc, seat)]
    elif size in doc["blind"]:
        chances = [1 / players] * size
    else:
        hand = doc["hands"][seat]
        rivals: list[float] = [keenness(doc, s) for s in range(players) if s != seat]
        chances = card_chances(hand, trumps, rivals, unseen_cards(hand))

    made: list[int] = [bid for bid in doc["bids"] if bid is not None]
    left_each: float = (size - sum(made)) / (players - len(made))
    pull: float = TABLE_PULL * len(made) / (players - 1) * (left_each - sum(chances))
    spread: list[float] = trick_spread(chances)
    seen: list[float] = [
        *shape(hand, chances, trumps),
        size,
        players,
        len(made),
        sum(made),
        left_each,
        sum(bid == 0 for bid in made),
        size == HEAD_SIZE,
        size in doc["blind"],
    ]
    return {
        bid: (
            expected_blobs(bid - pull + BID_SHADE, spread),
            [*seen, bid, bid == 0, bid - sum(chances), abs(bid - sum(chances)), bid - left_each],
        )
        for bid in range(size + 1)
    }


def play_options(doc: Doc, seat: int) -> dict[str, Option]:
    """Every card that may be played, using only what a person in this seat could see."""
    hand: list[str] = doc["hands"][seat]
    trumps: str | None = doc["trumps"]
    trick: list[Doc] = doc["trick"]
    need: int = doc["bids"][seat] - doc["tricks_won"][seat]
    unseen: Unseen = unseen_cards(hand + doc["played"])
    rivals: dict[int, float] = {s: keenness(doc, s) for s in doc["order"] if s != seat}
    to_come: list[float] = [rivals[s] for s in doc["order"][doc["index"] + 1 :]]
    best: str | None = winning_play(trick, trumps)["card"] if trick else None
    wanted: int = sum(max(0, doc["bids"][s] - doc["tricks_won"][s]) for s in rivals)

    options: dict[str, Option] = {}
    for card in legal_cards(doc, seat):
        led: str = suit(trick[0]["card"]) if trick else suit(card)
        now: float = 0
        if best is None or beats(card, best, trumps):
            now = win_chance(card, led, trumps, to_come, len(hand), unseen)
        rest: list[str] = [c for c in hand if c != card]
        chances: list[float] = card_chances(rest, trumps, list(rivals.values()), unseen)
        spread: list[float] = trick_spread(chances)
        guess: float = now * expected_blobs(need - 1, spread)
        guess += (1 - now) * expected_blobs(need, spread)
        options[card] = (
            guess,
            [
                *shape(rest, chances, trumps),
                now,
                need,
                need <= 0,
                need - now - sum(chances),
                abs(need - now - sum(chances)),
                len(rivals),
                len(to_come),
                sum(to_come),
                sum(keen == 1 for keen in rivals.values()),
                wanted,
                len(hand) - wanted - max(0, need),
                not trick,
                suit(card) == trumps,
                len(unseen[trumps]) if trumps else 0,
                strength(card),
                guess,
            ],
        )
    return options


def correction(kind: str, seen: list[float]) -> float:
    """What the network adds to the agent's own estimate, learned by playing itself."""
    values: list[float] = seen
    layers: list[Any] = NETWORK.get(kind, [])
    for depth, (weights, biases) in enumerate(layers):
        values = [
            sum(map(mul, row, values)) + bias for row, bias in zip(weights, biases, strict=True)
        ]
        if depth < len(layers) - 1:
            values = [max(0.0, value) for value in values]
    return values[0] if layers else 0.0


def judge(kind: str, options: dict[Any, Option]) -> dict[Any, float]:
    """How many blobs the agent expects to end the hand with after each choice."""
    return {choice: guess + correction(kind, seen) for choice, (guess, seen) in options.items()}


def agent_level(players: int) -> float:
    """How far out a new agent's judgement tends to be."""
    sharpest, typical, sloppiest = JUDGEMENT_ERRORS[players]
    level: float = random.gauss(0, 1 / BELL_CURVE_ENDS)
    level = max(-1, min(1, level))
    furthest: float = sloppiest if level > 0 else sharpest
    return round(typical + abs(level) * (furthest - typical), 2)


def misjudgement(error: float, cards: int) -> float:
    """How far out the agent is this time. It is harder to judge a full hand than a small one."""
    return random.gauss(0, error * math.sqrt(cards / max(HAND_SIZES)))


def agent_bid(doc: Doc, seat: int, error: float = 0) -> int:
    """`error` is how far out the agent's judgement tends to be with a full hand."""
    blobs_for: dict[int, float] = judge("bid", bid_options(doc, seat))
    size: int = doc["hand_size"]
    return min(allowed_bids(doc, seat), key=lambda b: blobs_for[b] + misjudgement(error, size))


def agent_play(doc: Doc, seat: int, error: float = 0) -> str:
    """Play whichever card should leave the agent closest to its bid: winning while it needs
    tricks, and otherwise ducking and throwing away the cards most likely to win one."""
    if len(legal_cards(doc, seat)) == 1:
        return legal_cards(doc, seat)[0]
    blobs_for: dict[str, float] = judge("play", play_options(doc, seat))
    size: int = len(doc["hands"][seat])
    return min(blobs_for, key=lambda card: blobs_for[card] + misjudgement(error, size))


def run(doc: Doc) -> None:
    """Let the agents that are due act, until a person is needed or the hand ends."""
    for _ in range(MAX_STEPS_PER_REQUEST):
        if doc["phase"] not in ("bid", "play"):
            return
        seat: int = doc["turn"]
        if doc["seats"][seat]["kind"] != "bot" or not rooms.agent_ready(doc):
            return
        error: float = doc["errors"][seat]
        if doc["phase"] == "bid":
            make_bid(doc, seat, agent_bid(doc, seat, error))
        else:
            play_card(doc, seat, agent_play(doc, seat, error))

    raise GameError("The agents did not finish their turns")


# --- what people do ---


def hidden(doc: Doc, seat: int) -> str | None:
    """Why a player may not look at their own cards now, or None if they may."""
    if doc["hand_size"] == HEAD_SIZE:
        return "head"
    if doc["hand_size"] in doc["blind"] and doc["bids"][seat] is None:
        return "blind"
    return None


def record_decision(doc: Doc, seat: int, kind: str, choice: Any, agent: Any) -> None:
    """Keep what a person chose beside what the agent would have done, for calibration."""
    if doc["decisions"] + len(doc["record"]) >= MAX_RECORDED_DECISIONS:
        return
    doc["record"].append(
        {
            "game": doc["games_played"] + 1,
            "hand_number": doc["hand_number"],
            "hand_size": doc["hand_size"],
            "seat": seat,
            "dealer": doc["dealer"],
            "type": kind,
            "hand": None if hidden(doc, seat) else list(doc["hands"][seat]),
            "trumps": doc["trumps"],
            "bids": list(doc["bids"]),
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
    if doc["phase"] not in ("bid", "play"):
        raise GameError("There is no hand in play")

    seat: int = doc["people"][person]["seat"]
    if doc["turn"] != seat:
        raise GameError("It is not your turn")
    if action.get("type") != doc["phase"]:
        raise GameError("Bid first" if doc["phase"] == "bid" else "Play a card")

    if doc["phase"] == "bid":
        bid: object = action.get("bid")
        if not isinstance(bid, int) or isinstance(bid, bool) or not 0 <= bid <= doc["hand_size"]:
            raise GameError(f"Bid a number from 0 to {doc['hand_size']}")
        if bid == blocked_bid(doc, seat):
            raise GameError(f"The dealer cannot bid {bid}: the bids would add up to the tricks")
        record_decision(doc, seat, "bid", bid, agent_bid(doc, seat))
        make_bid(doc, seat, bid)

    elif hidden(doc, seat):
        play_card(doc, seat, doc["hands"][seat][0])  # They cannot name a card they have not seen

    else:
        card: object = action.get("card")
        if not isinstance(card, str) or card not in doc["hands"][seat]:
            raise GameError("That card is not in your hand")
        if card not in legal_cards(doc, seat):
            raise GameError("You have to follow suit")
        record_decision(doc, seat, "play", card, agent_play(doc, seat))
        play_card(doc, seat, card)

    run(doc)


def advance(doc: Doc, request: Doc) -> None:
    """Deal the next hand, or show the scores on the doors first. Anyone can ask, saying which
    phase they are looking at, so that two people asking at once only move on once."""
    if doc["phase"] not in BETWEEN_HANDS or request.get("phase") != doc["phase"]:
        return
    if request.get("hand_number") != doc["hand_number"]:
        return
    if doc["phase"] == "hand_over" and doc["hand_number"] == SCORES_AFTER:
        doc["phase"] = "scores"
        return
    doc["dealer"] = (doc["dealer"] + 1) % len(doc["seats"])
    deal_hand(doc)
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
    my_turn: bool = doc["turn"] == seat
    why_hidden: str | None = hidden(doc, seat)
    on_heads: bool = doc["hand_size"] == HEAD_SIZE
    scores_shown: bool = doc["phase"] in ("scores", "game_over")
    totals: list[int] = total_blobs(doc)

    return {
        "id": doc["id"],
        "kind": KIND,
        "version": doc["version"],
        "you": seat,
        "host": person == HOST,
        "phase": doc["phase"],
        "hand_size": doc["hand_size"],
        "hand_number": doc["hand_number"],
        "hand_sizes": hand_sizes(doc),
        "blind": doc["blind"],
        "games_played": doc["games_played"],
        "dealer": doc["dealer"],
        "trumps": doc["trumps"],
        "turn": doc["turn"],
        "seats": [
            {
                "name": info["name"],
                "kind": info["kind"],
                "bid": doc["bids"][index],
                "tricks": doc["tricks_won"][index],
                "blobs": totals[index] if scores_shown else None,
                # In the hand of 1, everyone's card is on show to the other players
                "card": doc["hands"][index][0]
                if on_heads and index != seat and doc["hands"][index]
                else None,
            }
            for index, info in enumerate(doc["seats"])
        ],
        "trick": doc["trick"] if doc["phase"] == "play" else [],
        "last_trick": doc["last_trick"],
        "hidden": why_hidden,
        "cards": len(doc["hands"][seat]),
        "hand": [] if why_hidden else list(doc["hands"][seat]),
        "legal": legal_cards(doc, seat)
        if my_turn and doc["phase"] == "play" and not why_hidden
        else [],
        "blocked_bid": blocked_bid(doc, seat) if my_turn and doc["phase"] == "bid" else None,
        "result": doc["rounds"][-1] if doc["phase"] in ("hand_over", "game_over") else None,
        "rounds": doc["rounds"] if scores_shown else [],
        "scores_next": doc["phase"] == "hand_over" and doc["hand_number"] == SCORES_AFTER,
        "winners": doc["winners"],
    }
