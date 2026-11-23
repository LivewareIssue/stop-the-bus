"""An online game of Stop the Bus for two people and two rules-based agents.

The game runs on the same engine as the simulations (`Game`, `Round`, `SimpleAgent`). Everything
about a game lives in one JSON document, so the server needs no memory between requests: each
request loads the document, rebuilds the engine objects, applies one action, lets the agents
play until a person is needed again, and saves it back.

People are identified by a secret key that is part of their link. A person only ever receives
their own hand.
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

# Seats in play order. People and agents alternate, so each person plays after an agent.
SEAT_KINDS: tuple[str, ...] = ("human", "bot", "human", "bot")
BOT_NAMES: tuple[str, ...] = ("Agent A", "Agent B")
HOST_SEAT: int = 0
GUEST_SEAT: int = 2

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


# --- starting games and rounds ---


def new_game(host_name: object, lives: object) -> Doc:
    if not isinstance(lives, int) or isinstance(lives, bool) or not MIN_LIVES <= lives <= MAX_LIVES:
        raise GameError(f"Starting lives must be between {MIN_LIVES} and {MAX_LIVES}")

    bot_names = iter(BOT_NAMES)
    seats: list[Doc] = []
    for seat, kind in enumerate(SEAT_KINDS):
        if kind == "bot":
            seats.append({"name": next(bot_names), "kind": "bot", "joined": True})
        else:
            seats.append(
                {
                    "name": clean_name(host_name, "Player 1") if seat == HOST_SEAT else "Player 2",
                    "kind": "human",
                    "key": secrets.token_urlsafe(12),
                    "joined": seat == HOST_SEAT,
                }
            )

    now: int = int(time.time())
    doc: Doc = {
        "id": secrets.token_urlsafe(9),
        "version": 0,
        "created": now,
        "expires": now + GAME_LIFETIME_SECONDS,
        "seats": seats,
        "starting_lives": lives,
        "games_played": 0,
        # Decisions made during the current request. The caller files them away separately,
        # so the game document stays small however long people play.
        "record": [],
        "decisions": 0,
    }
    deal_game(doc)
    return doc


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
    doc["log"] = []
    doc["drawn"] = None
    doc["phase"] = "discard"  # The first player is dealt a fourth card and opens by throwing one
    play_bots(doc, game, round)
    save_engine(doc, game, round if doc["phase"] in ("draw", "discard", "stop") else None)


def seat_of(doc: Doc, key: object) -> int:
    for seat, info in enumerate(doc["seats"]):
        if info["kind"] != "human" or not isinstance(key, str):
            continue
        if secrets.compare_digest(info["key"].encode("utf-8"), key.encode("utf-8")):
            return seat
    raise GameError("That link is not for this game")


# --- playing ---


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
            doc["log"].append(
                {"p": seat, "a": "draw", "src": "deck" if from_deck else "discard"}
                | ({} if from_deck else {"card": card_code(card)})
            )

        thrown: Card = agent.discard(view)
        doc["log"].append({"p": seat, "a": "discard", "card": card_code(thrown)})

        if agent.stop_the_bus(view):
            doc["log"].append({"p": seat, "a": "stop"})

        end_turn(doc, game, round)

    raise GameError("The agents did not finish their turns")


def record_decision(doc: Doc, game: Game, round: Round, seat: int, choice: Any, agent: Any) -> None:
    """Keep what a person chose beside what the agent would have done, for calibration."""
    if doc["decisions"] + len(doc["record"]) >= MAX_RECORDED_DECISIONS:
        return

    stopper: int | None = next((e["p"] for e in doc["log"] if e["a"] == "stop"), None)
    doc["record"].append(
        {
            "game": doc["games_played"] + 1,
            "round": doc["round_number"],
            "turn": round.turn,
            "seat": seat,
            "phase": doc["phase"],
            "hand": codes(round.current_hand),
            "top": card_code(round.discard_pile[-1]) if round.discard_pile else None,
            "stopped_by": stopper,
            "lives": list(game.lives),
            "choice": choice,
            "agent": agent,
        }
    )


def act(doc: Doc, seat: int, action: object) -> None:
    """Apply one action by a person, then let the agents play on."""
    if not isinstance(action, dict):
        raise GameError("Expected an action")

    game, round = load_engine(doc)
    if round is None or doc["phase"] not in ("draw", "discard", "stop"):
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
            doc["log"].append({"p": seat, "a": "draw", "src": "deck"})
        else:
            card = round.draw_from_discard()
            doc["log"].append({"p": seat, "a": "draw", "src": "discard", "card": card_code(card)})

        doc["drawn"] = card_code(card)
        doc["phase"] = "discard"

    elif kind == "discard":
        thrown: Card = parse_card(action.get("card"))
        if thrown not in hand:
            raise GameError("That card is not in your hand")

        agent_index, _ = SimpleAgent.compute_discard_index(hand)
        record_decision(doc, game, round, seat, card_code(thrown), card_code(hand[agent_index]))

        round.discard(hand.index(thrown))
        doc["log"].append({"p": seat, "a": "discard", "card": card_code(thrown)})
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
            doc["log"].append({"p": seat, "a": "stop"})
        end_turn(doc, game, round)

    play_bots(doc, game, round)
    save_engine(doc, game, round if doc["phase"] in ("draw", "discard", "stop") else None)


def next_round(doc: Doc, round_number: object) -> None:
    """Deal the next round. Either person can ask; asking twice deals once."""
    if doc["phase"] != "round_over" or round_number != doc["round_number"]:
        return
    game, _ = load_engine(doc)
    doc["showdown"] = None
    deal_round(doc, game)


def play_again(doc: Doc, games_played: object) -> None:
    """Start a fresh game with the same people. Asking twice starts one game."""
    if doc["phase"] != "game_over" or games_played != doc["games_played"]:
        return
    deal_game(doc)


def join(doc: Doc, seat: int, name: object) -> None:
    info: Doc = doc["seats"][seat]
    info["name"] = clean_name(name, info["name"])
    info["joined"] = True


# --- what one person is allowed to see ---


def last_moves(doc: Doc) -> dict[int, Doc]:
    """Each player's most recent visible move this round."""
    moves: dict[int, Doc] = {}
    drew: dict[int, Doc] = {}
    for event in doc["log"]:
        seat: int = event["p"]
        if event["a"] == "draw":
            drew[seat] = event
            moves[seat] = {"source": event["src"], "took": event.get("card"), "threw": None}
        elif event["a"] == "discard":
            opened: bool = seat not in drew
            previous: Doc = moves.get(seat, {})
            moves[seat] = {
                "source": None if opened else previous.get("source"),
                "took": None if opened else previous.get("took"),
                "threw": event["card"],
            }
            drew.pop(seat, None)
    return moves


def view(doc: Doc, seat: int) -> Doc:
    game, round = load_engine(doc)
    moves: dict[int, Doc] = last_moves(doc)
    stopper: int | None = next((e["p"] for e in doc["log"] if e["a"] == "stop"), None)
    in_play: bool = round is not None

    seats: list[Doc] = []
    for index, info in enumerate(doc["seats"]):
        position: int | None = (
            round.players.index(index) if round and index in round.players else None
        )
        seats.append(
            {
                "name": info["name"],
                "kind": info["kind"],
                "joined": info["joined"],
                "lives": game.lives[index],
                "playing": position is not None,
                "move": moves.get(index),
                "holds": codes(round.certain_holds[position])
                if round and position is not None
                else [],
                "stopped": stopper == index,
            }
        )

    mine: int | None = round.players.index(seat) if round and seat in round.players else None
    current: int | None = round.current_player if round else None
    result: Doc = {
        "id": doc["id"],
        "version": doc["version"],
        "you": seat,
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
        "value": hand_value(round.hands[mine]) if round and mine is not None and in_play else None,
        "showdown": doc["showdown"],
        "winner": doc["winner"],
    }

    # Only the host is given the other person's link, to pass on
    if seat == HOST_SEAT:
        result["guest_key"] = doc["seats"][GUEST_SEAT]["key"]

    return result
