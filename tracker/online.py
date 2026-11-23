"""An online game of Stop the Bus for any mix of people and rules-based agents.

The game runs on the same engine as the simulations (`Game`, `Round`, `SimpleAgent`). Everything
about a game lives in one JSON document, so the server needs no memory between requests: each
request loads the document, rebuilds the engine objects, applies one action, lets the agents
play until a person is needed again, and saves it back.

A game starts as a waiting room. Whoever created it is the host; other people join through one
shared link, the host chooses how many agents sit in, and then deals. From then on each person
is identified by a secret key that is part of their own link, and only ever receives their own
hand.
"""

import copy
import secrets
import time
from collections import deque
from typing import Any

from stop_the_bus.Card import Card, Rank, Suit
from stop_the_bus.Game import Game, Round
from stop_the_bus.Hand import Hand, hand_value, is_prile
from stop_the_bus.SimpleAgent import SimpleAgent

type Doc = dict[str, Any]

MIN_PLAYERS: int = 2
# 3 cards each and one extra leaves at least half the pack to draw from
MAX_PLAYERS: int = 8
HOST: int = 0

MIN_LIVES: int = 1
MAX_LIVES: int = 9
MAX_NAME_LENGTH: int = 14
MAX_RECORDED_DECISIONS: int = 600
# Agents always finish their turn, but never loop forever on a corrupt document
MAX_BOT_TURNS_PER_REQUEST: int = 400
GAME_LIFETIME_SECONDS: int = 14 * 24 * 60 * 60

RANKS: dict[str, Rank] = {
    "A": Rank.Ace,
    "2": Rank.Two,
    "3": Rank.Three,
    "4": Rank.Four,
    "5": Rank.Five,
    "6": Rank.Six,
    "7": Rank.Seven,
    "8": Rank.Eight,
    "9": Rank.Nine,
    "10": Rank.Ten,
    "J": Rank.Jack,
    "Q": Rank.Queen,
    "K": Rank.King,
}
SUITS: dict[str, Suit] = {
    "S": Suit.Spades,
    "H": Suit.Hearts,
    "D": Suit.Diamonds,
    "C": Suit.Clubs,
}
RANK_CODES: dict[Rank, str] = {rank: code for code, rank in RANKS.items()}
SUIT_CODES: dict[Suit, str] = {suit: code for code, suit in SUITS.items()}


class GameError(ValueError):
    """A request that cannot be applied to the game as it stands."""


def parse_card(code: object) -> Card:
    """Parse a card written as rank then suit letter, e.g. "10S" or "AH"."""
    if not isinstance(code, str) or code[:-1] not in RANKS or code[-1:] not in SUITS:
        raise GameError(f"Not a card: {code!r}")
    return Card(SUITS[code[-1]], RANKS[code[:-1]])


def card_code(card: Card) -> str:
    return RANK_CODES[card.rank] + SUIT_CODES[card.suit]


def codes(cards: Any) -> list[str]:
    return [card_code(card) for card in cards]


def clean_name(name: object, fallback: str) -> str:
    if not isinstance(name, str):
        return fallback
    return " ".join(name.split())[:MAX_NAME_LENGTH] or fallback


# --- turning the engine's objects into JSON and back ---


def dump_round(round: Round) -> Doc:
    return {
        "deck": codes(round.deck),
        "discard_pile": codes(round.discard_pile),
        "players": list(round.players),
        "turn": round.turn,
        "hands": [codes(hand) for hand in round.hands],
        "certain_holds": [codes(hand) for hand in round.certain_holds],
        "turns_remaining": round.turns_remaining,
    }


def load_engine(doc: Doc) -> tuple[Game, Round | None]:
    game: Game = Game(doc["game"]["player_count"])
    game.lives = list(doc["game"]["lives"])
    game.dealer = doc["game"]["dealer"]

    saved: Doc | None = doc["round"]
    if saved is None:
        return game, None

    # Round.__init__ deals a fresh hand, so rebuild the saved one field by field instead
    round: Round = Round.__new__(Round)
    round.game = game
    round.deck = deque(parse_card(code) for code in saved["deck"])
    round.discard_pile = deque(parse_card(code) for code in saved["discard_pile"])
    round.players = list(saved["players"])
    round.turn = saved["turn"]
    round.hands = [[parse_card(code) for code in hand] for hand in saved["hands"]]
    round.certain_holds = [[parse_card(code) for code in hand] for hand in saved["certain_holds"]]
    round.turns_remaining = saved["turns_remaining"]
    return game, round


def save_engine(doc: Doc, game: Game, round: Round | None) -> None:
    doc["game"] = {
        "player_count": game.player_count,
        "lives": list(game.lives),
        "dealer": game.dealer,
    }
    doc["round"] = None if round is None else dump_round(round)


def upgrade(doc: Doc) -> None:
    """Bring a game saved by the first version, which always had two people and two agents and
    kept every move of the round, into the current shape. Does nothing to a current game."""
    if "people" in doc:
        return

    doc["people"] = [
        {"name": info["name"], "key": info["key"], "seat": seat}
        for seat, info in enumerate(doc["seats"])
        if info["kind"] == "human"
    ]
    doc["bots"] = sum(1 for info in doc["seats"] if info["kind"] == "bot")
    doc["seats"] = [{"name": info["name"], "kind": info["kind"]} for info in doc["seats"]]
    doc["join"] = secrets.token_urlsafe(9)

    doc["moves"] = {}
    doc["stopper"] = None
    for event in doc.pop("log"):
        if event["a"] == "draw":
            took: str | None = event.get("card")
            note_draw(doc, event["p"], event["src"], None if took is None else parse_card(took))
        elif event["a"] == "discard":
            note_discard(doc, event["p"], parse_card(event["card"]))
        else:
            doc["stopper"] = event["p"]


# --- the waiting room ---


def check_bots(bots: object, people: int) -> int:
    if not isinstance(bots, int) or isinstance(bots, bool) or bots < 0:
        raise GameError("The number of agents must be a whole number")
    if people + bots > MAX_PLAYERS:
        raise GameError(f"A game can have at most {MAX_PLAYERS} players")
    return bots


def new_game(host_name: object, lives: object, bots: object) -> Doc:
    if not isinstance(lives, int) or isinstance(lives, bool) or not MIN_LIVES <= lives <= MAX_LIVES:
        raise GameError(f"Starting lives must be between {MIN_LIVES} and {MAX_LIVES}")

    now: int = int(time.time())
    return {
        "id": secrets.token_urlsafe(9),
        "version": 0,
        "created": now,
        "expires": now + GAME_LIFETIME_SECONDS,
        "phase": "lobby",
        # Anyone with this code can take a place until the host deals
        "join": secrets.token_urlsafe(9),
        "people": [{"name": clean_name(host_name, "Player 1"), "key": secrets.token_urlsafe(12)}],
        "bots": check_bots(bots, 1),
        "starting_lives": lives,
        "seats": [],
        "game": None,
        "round": None,
        "round_number": 0,
        # Each player's latest visible move this round, and who stopped the bus
        "moves": {},
        "stopper": None,
        "drawn": None,
        "showdown": None,
        "winner": None,
        "games_played": 0,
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


def join_game(doc: Doc, code: object, name: object) -> str:
    """Take a place in the waiting room. Returns the new person's own key."""
    if not isinstance(code, str) or not secrets.compare_digest(
        doc["join"].encode("utf-8"), code.encode("utf-8")
    ):
        raise GameError("That link is not for this game")
    if doc["phase"] != "lobby":
        raise GameError("That game has already started")
    if len(doc["people"]) + doc["bots"] >= MAX_PLAYERS:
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


def set_bots(doc: Doc, person: int, bots: object) -> None:
    if doc["phase"] != "lobby":
        raise GameError("That game has already started")
    if person != HOST:
        raise GameError("Only the host can change the agents")
    doc["bots"] = check_bots(bots, len(doc["people"]))


def start(doc: Doc, person: int) -> None:
    """Seat everyone and deal the first round. Asking twice deals once."""
    if doc["phase"] != "lobby":
        return
    if person != HOST:
        raise GameError("Only the host can start the game")

    people: int = len(doc["people"])
    bots: int = doc["bots"]
    if people + bots < MIN_PLAYERS:
        raise GameError(
            "A game needs at least 2 players. Add an agent or wait for someone to join."
        )

    # Spread the agents evenly between the people, with the host in the first seat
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

    deal_game(doc)


# --- dealing ---


def deal_game(doc: Doc) -> None:
    """Reset everyone's lives and deal the first round."""
    game: Game = Game(len(doc["seats"]), doc["starting_lives"])
    doc["round_number"] = 0
    doc["winner"] = None
    doc["showdown"] = None
    save_engine(doc, game, None)
    deal_round(doc, game)


def deal_round(doc: Doc, game: Game) -> None:
    round: Round = game.start_round()
    doc["round_number"] += 1
    doc["moves"] = {}
    doc["stopper"] = None
    doc["drawn"] = None
    doc["phase"] = "discard"  # The first player is dealt a fourth card and opens by throwing one
    play_bots(doc, game, round)
    save_engine(doc, game, round if doc["phase"] in ("draw", "discard", "stop") else None)


# --- playing ---


def note_draw(doc: Doc, seat: int, source: str, card: Card | None = None) -> None:
    """Remember what everyone saw: where a player drew from, and the card if it was face up."""
    doc["moves"][str(seat)] = {
        "source": source,
        "took": None if card is None else card_code(card),
        "threw": None,
    }


def note_discard(doc: Doc, seat: int, card: Card) -> None:
    move: Doc | None = doc["moves"].get(str(seat))
    if move is not None and move["threw"] is None:
        move["threw"] = card_code(card)
    else:
        # No draw came first, so this is the opening throw of the round
        doc["moves"][str(seat)] = {"source": None, "took": None, "threw": card_code(card)}


def end_turn(doc: Doc, game: Game, round: Round) -> None:
    round.advance_turn()
    doc["drawn"] = None
    if round.has_turns_remaining:
        doc["phase"] = "draw"
    else:
        finish_round(doc, game, round)


def finish_round(doc: Doc, game: Game, round: Round) -> None:
    lives_before: list[int] = list(game.lives)
    hands: dict[str, list[str]] = {
        str(player): codes(round.hands[i]) for i, player in enumerate(round.players)
    }
    values: dict[str, int] = {
        str(player): hand_value(round.hands[i]) for i, player in enumerate(round.players)
    }
    priles: list[int] = [
        player for i, player in enumerate(round.players) if is_prile(round.hands[i])
    ]

    round.end_round()
    game.rotate_dealer()

    doc["showdown"] = {
        "hands": hands,
        "values": values,
        "priles": priles,
        "lives_before": lives_before,
        "lives_after": list(game.lives),
    }

    humans_alive: bool = any(
        info["kind"] == "human" and game.lives[seat] > 0 for seat, info in enumerate(doc["seats"])
    )
    if game.live_player_count <= 1 or not humans_alive:
        doc["phase"] = "game_over"
        doc["games_played"] += 1
        survivors: list[int] = list(game.live_players)
        doc["winner"] = survivors[0] if len(survivors) == 1 else None
    else:
        doc["phase"] = "round_over"


def play_bots(doc: Doc, game: Game, round: Round) -> None:
    """Let the agents take their turns until a person has to act or the round ends."""
    for _ in range(MAX_BOT_TURNS_PER_REQUEST):
        if doc["phase"] not in ("draw", "discard"):
            return

        seat: int = round.current_player
        if doc["seats"][seat]["kind"] != "bot":
            return

        agent: SimpleAgent = SimpleAgent()
        view = round.current_view()

        if doc["phase"] == "draw":
            card, from_deck = agent.draw(view)
            note_draw(doc, seat, "deck" if from_deck else "discard", None if from_deck else card)

        note_discard(doc, seat, agent.discard(view))

        if agent.stop_the_bus(view):
            doc["stopper"] = seat

        end_turn(doc, game, round)

    raise GameError("The agents did not finish their turns")


def record_decision(doc: Doc, game: Game, round: Round, seat: int, choice: Any, agent: Any) -> None:
    """Keep what a person chose beside what the agent would have done, for calibration."""
    if doc["decisions"] + len(doc["record"]) >= MAX_RECORDED_DECISIONS:
        return

    doc["record"].append(
        {
            "game": doc["games_played"] + 1,
            "round": doc["round_number"],
            "turn": round.turn,
            "seat": seat,
            "phase": doc["phase"],
            "hand": codes(round.current_hand),
            "top": card_code(round.discard_pile[-1]) if round.discard_pile else None,
            "stopped_by": doc["stopper"],
            "lives": list(game.lives),
            "choice": choice,
            "agent": agent,
        }
    )


def act(doc: Doc, person: int, action: object) -> None:
    """Apply one action by a person, then let the agents play on."""
    if not isinstance(action, dict):
        raise GameError("Expected an action")
    if doc["phase"] not in ("draw", "discard", "stop") or doc["round"] is None:
        raise GameError("There is no round in play")

    seat: int = doc["people"][person]["seat"]
    game, round = load_engine(doc)
    if round is None:
        raise GameError("There is no round in play")
    if round.current_player != seat:
        raise GameError("It is not your turn")

    kind: object = action.get("type")
    if kind != doc["phase"]:
        raise GameError(f"You need to {doc['phase']} now")

    hand: Hand = round.current_hand

    if kind == "draw":
        source: object = action.get("source")
        if source not in ("deck", "discard"):
            raise GameError("Draw from the deck or the discard pile")
        if source == "discard" and not round.discard_pile:
            raise GameError("The discard pile is empty")

        agent_takes: bool = bool(round.discard_pile) and SimpleAgent.should_take_discard(
            hand, round.discard_pile[-1]
        )
        record_decision(doc, game, round, seat, source, "discard" if agent_takes else "deck")

        if source == "deck":
            card: Card = round.draw_from_deck()
            note_draw(doc, seat, "deck")
        else:
            card = round.draw_from_discard()
            note_draw(doc, seat, "discard", card)

        doc["drawn"] = card_code(card)
        doc["phase"] = "discard"

    elif kind == "discard":
        thrown: Card = parse_card(action.get("card"))
        if thrown not in hand:
            raise GameError("That card is not in your hand")

        agent_index, _ = SimpleAgent.compute_discard_index(hand)
        record_decision(doc, game, round, seat, card_code(thrown), card_code(hand[agent_index]))

        round.discard(hand.index(thrown))
        note_discard(doc, seat, thrown)
        doc["drawn"] = None

        if round.can_stop_the_bus():
            doc["phase"] = "stop"
        else:
            end_turn(doc, game, round)

    else:
        stop: object = action.get("stop")
        if not isinstance(stop, bool):
            raise GameError("Say whether you stop the bus")

        # Ask the agent on a copy, since it stops the bus as it answers
        trial: Round = copy.deepcopy(round)
        record_decision(
            doc, game, round, seat, stop, SimpleAgent().stop_the_bus(trial.current_view())
        )

        if stop:
            round.stop_the_bus()
            doc["stopper"] = seat
        end_turn(doc, game, round)

    play_bots(doc, game, round)
    save_engine(doc, game, round if doc["phase"] in ("draw", "discard", "stop") else None)


def next_round(doc: Doc, round_number: object) -> None:
    """Deal the next round. Anyone can ask; asking twice deals once."""
    if doc["phase"] != "round_over" or round_number != doc["round_number"]:
        return
    game, _ = load_engine(doc)
    doc["showdown"] = None
    deal_round(doc, game)


def play_again(doc: Doc, games_played: object) -> None:
    """Start a fresh game with the same players. Asking twice starts one game."""
    if doc["phase"] != "game_over" or games_played != doc["games_played"]:
        return
    deal_game(doc)


# --- what one person is allowed to see ---


def lobby_view(doc: Doc, person: int) -> Doc:
    return {
        "id": doc["id"],
        "version": doc["version"],
        "phase": "lobby",
        "you": person,
        "host": person == HOST,
        "people": [info["name"] for info in doc["people"]],
        "bots": doc["bots"],
        "starting_lives": doc["starting_lives"],
        "max_players": MAX_PLAYERS,
        "min_players": MIN_PLAYERS,
        "join": doc["join"],
    }


def view(doc: Doc, person: int) -> Doc:
    if doc["phase"] == "lobby":
        return lobby_view(doc, person)

    seat: int = doc["people"][person]["seat"]
    game, round = load_engine(doc)
    stopper: int | None = doc["stopper"]

    seats: list[Doc] = []
    for index, info in enumerate(doc["seats"]):
        position: int | None = (
            round.players.index(index) if round and index in round.players else None
        )
        seats.append(
            {
                "name": info["name"],
                "kind": info["kind"],
                "lives": game.lives[index],
                "playing": position is not None,
                "move": doc["moves"].get(str(index)),
                "holds": codes(round.certain_holds[position])
                if round and position is not None
                else [],
                "stopped": stopper == index,
            }
        )

    mine: int | None = round.players.index(seat) if round and seat in round.players else None
    current: int | None = round.current_player if round else None
    return {
        "id": doc["id"],
        "version": doc["version"],
        "you": seat,
        "host": person == HOST,
        "phase": doc["phase"],
        "round_number": doc["round_number"],
        "games_played": doc["games_played"],
        "seats": seats,
        "current": current,
        "hand": codes(round.hands[mine]) if round and mine is not None else [],
        "drawn": doc["drawn"] if current == seat else None,
        "top": card_code(round.discard_pile[-1]) if round and round.discard_pile else None,
        "deck": len(round.deck) if round else 0,
        "stopped_by": stopper,
        "value": hand_value(round.hands[mine]) if round and mine is not None else None,
        "showdown": doc["showdown"],
        "winner": doc["winner"],
    }
