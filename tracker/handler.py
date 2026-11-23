"""AWS Lambda handler for the Stop the Bus pages.

Two pages share it:

- the tracker (`index.html`), for following a real game. Its endpoint `api/advise` asks the
  rules-based SimpleAgent what it would do with a hand and keeps no state.
- the online game (`play.html`), where any mix of people and agents play each other. Its
  endpoint `api/game` runs the game on the server and keeps it in a store between requests.

Every request must start with the secret path segment in TRACKER_TOKEN, so the function URL
on its own is not enough to reach either page.
"""

import base64
import hmac
import json
import os
from collections import deque
from pathlib import Path
from typing import Any

import online
from store import Store, default_store

from stop_the_bus.Card import Card, Rank, Suit
from stop_the_bus.Game import Game, Round
from stop_the_bus.Hand import Hand, hand_value
from stop_the_bus.SimpleAgent import SimpleAgent

TOKEN: str = os.environ.get("TRACKER_TOKEN", "")
INDEX_HTML: str = (Path(__file__).parent / "index.html").read_text(encoding="utf-8")
PLAY_HTML: str = (Path(__file__).parent / "play.html").read_text(encoding="utf-8")
STORE: Store = default_store()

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

MAX_BODY_BYTES: int = 2048


def parse_card(code: object) -> Card:
    """Parse a card written as rank then suit letter, e.g. "10S" or "AH"."""
    if not isinstance(code, str) or code[:-1] not in RANKS or code[-1:] not in SUITS:
        raise ValueError(f"Not a card: {code!r}")
    return Card(SUITS[code[-1]], RANKS[code[:-1]])


def card_code(card: Card) -> str:
    return RANK_CODES[card.rank] + SUIT_CODES[card.suit]


def stop_advice(hand: Hand, bus_stopped: bool) -> dict[str, Any]:
    """Ask the agent whether it would stop the bus holding this hand at the end of its turn."""
    round: Round = Game(2).start_round()
    round.hands[round.current_index] = list(hand)
    round.discard_pile = deque()
    if bus_stopped:
        round.turns_remaining = 1

    view = round.current_view()
    can_stop: bool = view.can_stop_the_bus
    return {"can_stop": can_stop, "stop": SimpleAgent().stop_the_bus(view)}


def advise(payload: object) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Expected a JSON object")

    phase: object = payload.get("phase")
    codes: object = payload.get("hand")
    if not isinstance(codes, list):
        raise ValueError("Expected 'hand' to be a list of cards")

    hand: Hand = [parse_card(code) for code in codes]
    if len(set(hand)) != len(hand):
        raise ValueError("The hand repeats a card")

    bus_stopped: bool = bool(payload.get("bus_stopped"))

    match phase:
        case "draw":
            if len(hand) != 3:
                raise ValueError("Drawing needs a hand of 3 cards")

            if payload.get("top") is None:
                return {"phase": "draw", "action": "deck", "use": None, "gain": 0}

            top_discard: Card = parse_card(payload["top"])
            if top_discard in hand:
                raise ValueError("The top discard is already in the hand")

            use, gain = SimpleAgent.classify_discard(hand, top_discard)
            take: bool = SimpleAgent.should_take_discard(hand, top_discard)
            return {
                "phase": "draw",
                "action": "take" if take else "deck",
                "use": use.name,
                "gain": gain,
                "value": hand_value(hand),
            }

        case "discard":
            if len(hand) != 4:
                raise ValueError("Discarding needs a hand of 4 cards")

            discard_index, _ = SimpleAgent.compute_discard_index(hand)
            kept: Hand = [card for i, card in enumerate(hand) if i != discard_index]
            return {
                "phase": "discard",
                "discard": card_code(hand[discard_index]),
                "value": hand_value(kept),
            }

        case "stop":
            if len(hand) != 3:
                raise ValueError("Stopping the bus needs a hand of 3 cards")

            return {"phase": "stop", "value": hand_value(hand), **stop_advice(hand, bus_stopped)}

        case _:
            raise ValueError("Expected 'phase' to be 'draw', 'discard' or 'stop'")


SAVE_ATTEMPTS: int = 4


def game_api(payload: object) -> dict[str, Any]:
    """Create, join, read or act on an online game. Returns what the asking person may see."""
    if not isinstance(payload, dict):
        raise ValueError("Expected a JSON object")

    op: object = payload.get("op")
    if op == "create":
        created: online.Doc = online.new_game(
            payload.get("name"), payload.get("lives", 5), payload.get("bots", 2)
        )
        STORE.create(created)
        return {
            "game": created["id"],
            "key": created["people"][online.HOST]["key"],
            "view": online.view(created, online.HOST),
        }

    game_id: object = payload.get("game")
    if not isinstance(game_id, str) or not game_id:
        raise ValueError("That game does not exist. It may have expired.")

    # If someone else saves first, look at the game again and reapply the request
    for _ in range(SAVE_ATTEMPTS):
        doc: online.Doc | None = STORE.get(game_id)
        if doc is None:
            raise ValueError("That game does not exist. It may have expired.")
        if "people" not in doc:
            raise ValueError("That game was made with an older version. Please start a new one.")

        before: str = json.dumps(doc, sort_keys=True)
        result: dict[str, Any] = {}
        if op == "join":
            result["key"] = online.join_game(doc, payload.get("code"), payload.get("name"))
            person: int = len(doc["people"]) - 1
            result["game"] = doc["id"]
        else:
            person = online.person_of(doc, payload.get("key"))

        if op == "state":
            if payload.get("version") == doc["version"]:
                return {"unchanged": True}
            return {"view": online.view(doc, person)}

        match op:
            case "join":
                pass
            case "bots":
                online.set_bots(doc, person, payload.get("bots"))
            case "start":
                online.start(doc, person)
            case "act":
                if payload.get("version") != doc["version"]:
                    # The table moved on since this person last looked: show them, don't guess
                    return {"view": online.view(doc, person), "conflict": True}
                online.act(doc, person, payload.get("action"))
            case "next":
                online.next_round(doc, payload.get("round_number"))
            case "again":
                online.play_again(doc, payload.get("games_played"))
            case _:
                raise ValueError("Unknown request")

        # Decisions made in this request are filed separately, so the game document stays small
        decisions: list[online.Doc] = doc["record"]
        first_sequence: int = doc["decisions"]
        doc["record"] = []
        doc["decisions"] = first_sequence + len(decisions)

        if json.dumps(doc, sort_keys=True) == before:
            return result | {"view": online.view(doc, person)}

        expected: int = doc["version"]
        doc["version"] = expected + 1
        if STORE.update(doc, expected):
            for offset, decision in enumerate(decisions):
                STORE.log(doc["id"], first_sequence + offset, decision, doc["expires"])
            return result | {"view": online.view(doc, person)}

    raise ValueError("The game is busy. Try again.")


def respond(status: int, body: str, content_type: str, **headers: str) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {
            "content-type": content_type,
            "cache-control": "no-store",
            "referrer-policy": "no-referrer",
            "x-content-type-options": "nosniff",
            **headers,
        },
        "body": body,
    }


def respond_json(status: int, data: dict[str, Any]) -> dict[str, Any]:
    return respond(status, json.dumps(data), "application/json")


def handler(event: dict[str, Any], context: object = None) -> dict[str, Any]:
    """Entry point for a Lambda function URL (payload format 2.0)."""
    method: str = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    path: str = event.get("rawPath", "/")
    segments: list[str] = path.strip("/").split("/")

    authorised: bool = bool(TOKEN) and hmac.compare_digest(
        segments[0].encode("utf-8"), TOKEN.encode("utf-8")
    )
    if not authorised:
        return respond(404, "Not found", "text/plain")

    route: str = "/".join(segments[1:])

    if method == "GET" and route == "":
        if not path.endswith("/"):
            return respond(308, "", "text/plain", location=f"/{TOKEN}/")
        return respond(200, INDEX_HTML, "text/html; charset=utf-8")

    if method == "GET" and route == "play":
        if not path.endswith("/"):
            return respond(308, "", "text/plain", location=f"/{TOKEN}/play/")
        return respond(200, PLAY_HTML, "text/html; charset=utf-8")

    if method == "POST" and route in ("api/advise", "api/game"):
        raw: str = event.get("body") or ""
        try:
            if event.get("isBase64Encoded"):
                raw = base64.b64decode(raw).decode("utf-8")
            if len(raw) > MAX_BODY_BYTES:
                raise ValueError("Request too large")
            payload: object = json.loads(raw)
            return respond_json(
                200, advise(payload) if route == "api/advise" else game_api(payload)
            )
        except (ValueError, KeyError, TypeError) as error:
            return respond_json(400, {"error": str(error)})

    return respond(404, "Not found", "text/plain")
