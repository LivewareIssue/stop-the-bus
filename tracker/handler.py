"""AWS Lambda handler for the card games site.

It serves a home page, the online games, the table trackers, and people's accounts:

- `home.html` lists the games and the games this phone has taken part in.
- `play.html` (Stop the Bus), `trumps.html` (Trumps), `sevens.html` (Sevens), `blob.html` (Blob),
  `whist.html` (German whist) and `codenames.html` (Codenames) are online games for any mix of
  people and agents. They share a stylesheet and the waiting-room code in `room.js`. Their endpoint
  `api/game` runs each game on the server and keeps it in a store between requests.
- `tracker.html` is for following a real game of Stop the Bus. Its endpoint `api/advise` asks
  the rules-based SimpleAgent what it would do with a hand and keeps no state.
- `blob-tracker.html` keeps score for a real game of Blob, entirely in the browser.
- `word-sets.html` is for importing words to play Codenames with. Its endpoint `api/words` is in
  `word_sets.py`.
- `login.html`, `account.html`, `settings.html` and `avatar.html` are for people's accounts. Their
  endpoint `api/account` is in `accounts.py`. What a game played for money costs is worked out in
  `money.py`, and saved in people's accounts together with the move that costs it.
- The home page also shows the games someone has been invited to. Its endpoint `api/invites` lists
  them, and `invites.py` describes them.

Every request must start with the secret path segment in TRACKER_TOKEN, so the function URL
on its own is not enough to reach any of it.
"""

import base64
import hmac
import json
import os
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

import accounts
import blob
import codenames
import invites
import money
import online
import rooms
import sevens
import trumps
import whist
import word_sets
from store import Store, default_store

from stop_the_bus.Card import Card, Rank, Suit
from stop_the_bus.Game import Game, Round
from stop_the_bus.Hand import Hand, hand_value
from stop_the_bus.SimpleAgent import SimpleAgent

TOKEN: str = os.environ.get("TRACKER_TOKEN", "")
HERE: Path = Path(__file__).parent
HTML: str = "text/html; charset=utf-8"

# Pages, by the folder each is served from. "" is the home page.
PAGES: dict[str, str] = {
    "": (HERE / "home.html").read_text(encoding="utf-8"),
    "play": (HERE / "play.html").read_text(encoding="utf-8"),
    "trumps": (HERE / "trumps.html").read_text(encoding="utf-8"),
    "sevens": (HERE / "sevens.html").read_text(encoding="utf-8"),
    "blob": (HERE / "blob.html").read_text(encoding="utf-8"),
    "whist": (HERE / "whist.html").read_text(encoding="utf-8"),
    "codenames": (HERE / "codenames.html").read_text(encoding="utf-8"),
    "word-sets": (HERE / "word-sets.html").read_text(encoding="utf-8"),
    "blob-tracker": (HERE / "blob-tracker.html").read_text(encoding="utf-8"),
    "tracker": (HERE / "tracker.html").read_text(encoding="utf-8"),
    "avatar": (HERE / "avatar.html").read_text(encoding="utf-8"),
    "login": (HERE / "login.html").read_text(encoding="utf-8"),
    "account": (HERE / "account.html").read_text(encoding="utf-8"),
    "settings": (HERE / "settings.html").read_text(encoding="utf-8"),
}
# Pages are folders, so that the links between them can be relative. If an address is missing its
# last slash the browser has to add it, because this site can be shared under an address it doesn't
# know, and so can't send anyone to the right one itself
ADD_SLASH: str = """<!DOCTYPE html>
<title>Card games</title>
<script>const to = new URL(location.href); to.pathname += "/"; location.replace(to);</script>
"""

# Files the pages load, with their content types
ASSETS: dict[str, tuple[str, str]] = {
    **{
        f"assets/{name}": ((HERE / name).read_text(encoding="utf-8"), "text/css; charset=utf-8")
        for name in ("site.css", "menu.css")
    },
    **{
        f"assets/{name}": (
            (HERE / name).read_text(encoding="utf-8"),
            "text/javascript; charset=utf-8",
        )
        for name in ("room.js", "tricks.js", "blob.js", "avatar.js", "accounts.js", "menu.js")
    },
}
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

# The most each endpoint reads. A phone can send every account it kept for itself in one go
MAX_BODY_BYTES: dict[str, int] = {
    "api/advise": 2048,
    "api/game": 2048,
    "api/account": 4 * 1024 * 1024,
    "api/words": 1024 * 1024,
    "api/invites": 2048,
}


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

            if bus_stopped:
                # The last turn: a certain gain is weighed against what a blind card is worth
                last_gain: int = SimpleAgent.last_turn_gain(hand, top_discard)
                blind: float = SimpleAgent.expected_blind_gain(hand, [top_discard])
                last_take: bool = SimpleAgent.should_take_discard_on_last_turn(hand, top_discard)
                return {
                    "phase": "draw",
                    "action": "take" if last_take else "deck",
                    "use": "LAST_TURN",
                    "gain": last_gain,
                    "blind": round(blind, 1),
                    "value": hand_value(hand),
                }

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

            if bus_stopped:
                discard_index: int = SimpleAgent.last_turn_discard_index(hand)
            else:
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

# The games the site can host. Each module runs one kind of game on a room's document.
MODULES: tuple[Any, ...] = (online, trumps, sevens, blob, whist, codenames)
GAMES: dict[str, Any] = {game.KIND: game for game in MODULES}


# What was wrong the last time everyone's balances were checked, which should be nothing
PROBLEMS: list[str] = []


def answer(doc: rooms.Doc, person: int) -> dict[str, Any]:
    """What one person may see: the game itself, everyone's avatars, and their own money."""
    game: Any = GAMES[doc.get("kind", online.KIND)]
    room: rooms.Doc = rooms.looks(doc) | rooms.ending(doc, person)
    book: rooms.Doc = money.statement(doc, person)
    if book:
        book["money"]["you"] = STORE.standing(book["money"]["account"])
    asked: rooms.Doc = invites.shown(doc) if STORE.keeps_accounts else {}
    return {"view": game.view(doc, person)} | room | book | asked


def save(before: rooms.Doc, doc: rooms.Doc) -> bool:
    """Save a game that has changed, along with what that does to people's accounts. Returns
    whether it was saved: it isn't if someone else saved it first."""
    expected: int = doc["version"]
    doc["version"] = expected + 1
    return STORE.update(doc, expected, money.entries(before, doc))


def account_api(payload: object) -> dict[str, Any]:
    if not STORE.keeps_accounts:
        raise ValueError("This site does not keep accounts")
    found: dict[str, Any] = accounts.api(STORE, payload)
    return found | ({"problems": PROBLEMS} if "people" in found else {})


def introduction(payload: dict[str, Any], account: rooms.Doc | None) -> rooms.Doc:
    """What a game keeps about someone new. If they are playing with an account it comes from
    there, whatever their phone says. `who` is the account they are logged in to, which for a
    game without money is only so that nobody invites them to it again."""
    if account is None:
        me: object = payload.get("me")
        known: bool = STORE.keeps_accounts and isinstance(me, str) and bool(STORE.standing(me))
        look: rooms.Doc | None = rooms.clean_look(payload.get("look"))
        return {"account": None, "who": me if known else None, "look": look}
    who: str = account["id"]
    return {"account": who, "who": who, "name": account["name"], "look": account["look"]}


def invites_api(payload: object) -> dict[str, Any]:
    """The games somebody has been invited to, after saying no to one of them if they ask to."""
    if not isinstance(payload, dict):
        raise ValueError("Expected a JSON object")
    if not STORE.keeps_accounts:
        raise ValueError("This site does not keep accounts")
    me: str = accounts.person_in(STORE, payload.get("me"))["id"]
    match payload.get("op"):
        case "list":
            pass
        case "decline":
            decline(payload.get("game"), me)
        case _:
            raise ValueError("Unknown request")
    return {
        "invites": [
            invites.describe(doc, me)
            for doc in STORE.invitations(me)
            if not rooms.is_full(doc, GAMES[doc["kind"]].MAX_PLAYERS)
        ]
    }


def decline(game_id: object, who: str) -> None:
    for _ in range(SAVE_ATTEMPTS):
        doc: rooms.Doc | None = STORE.get(game_id) if isinstance(game_id, str) else None
        if doc is None or who not in doc.get("invites", {}):
            return  # There is nothing left to say no to
        before: rooms.Doc = json.loads(json.dumps(doc))
        doc["invites"][who]["declined"] = True
        if save(before, doc):
            return
    raise ValueError("The game is busy. Try again.")


def game_api(payload: object) -> dict[str, Any]:
    """Create, join, read or act on an online game. Returns what the asking person may see."""
    if not isinstance(payload, dict):
        raise ValueError("Expected a JSON object")

    op: object = payload.get("op")
    if op == "create":
        kind: object = payload.get("kind", online.KIND)
        if kind not in GAMES:
            raise ValueError("Unknown game")
        settings: rooms.Doc = payload
        if kind == codenames.KIND:
            settings = payload | word_sets.for_new_game(STORE, payload.get("pack"))
        created: rooms.Doc = GAMES[kind].new_game(settings)
        money.set_up(created, payload)
        account: rooms.Doc | None = money.account_for(created, payload, STORE)
        created["people"][rooms.HOST] |= introduction(payload, account)
        asked: object = payload.get("invite", [])
        if not isinstance(asked, list):
            raise ValueError("Expected 'invite' to be a list")
        for who in asked:
            invites.send(created, rooms.HOST, who, GAMES[kind].MAX_PLAYERS, STORE)
        STORE.create(created)
        return {
            "game": created["id"],
            "key": created["people"][rooms.HOST]["key"],
        } | answer(created, rooms.HOST)

    game_id: object = payload.get("game")
    if not isinstance(game_id, str) or not game_id:
        raise ValueError("That game does not exist. It may have expired.")

    # If someone else saves first, look at the game again and reapply the request
    for _ in range(SAVE_ATTEMPTS):
        doc: rooms.Doc | None = STORE.get(game_id)
        if doc is None:
            raise ValueError("That game does not exist. It may have expired.")

        # Games saved before the site hosted more than one game are Stop the Bus
        game: Any = GAMES[doc.get("kind", online.KIND)]
        game.upgrade(doc)

        before: str = json.dumps(doc, sort_keys=True)
        result: dict[str, Any] = {}
        ended: bool = doc.get("ended", False)
        if op == "join":
            if ended:
                raise ValueError("That game has been ended")
            account = money.account_for(doc, payload, STORE)
            name: object = account["name"] if account else payload.get("name")
            result["key"] = rooms.join_room(doc, payload.get("code"), name, game.MAX_PLAYERS)
            person: int = len(doc["people"]) - 1
            doc["people"][person] = introduction(payload, account) | doc["people"][person]
            doc.get("invites", {}).pop(doc["people"][person]["who"], None)
            result["game"] = doc["id"]
        else:
            person = rooms.person_of(doc, payload.get("key"))
        closed: bool = money.close_if_abandoned(doc)

        match op:
            case _ if ended:
                pass  # Nothing more can happen in it, so just say so
            case "join":
                pass
            case "end":
                rooms.end_game(doc, person)
                money.close(doc)
            case "state":
                if not closed:
                    game.run(doc)  # An agent may be due to play
            case "sit" if hasattr(game, "sit"):
                game.sit(doc, person, payload)
            case "bots" if not hasattr(game, "sit"):
                rooms.set_bots(doc, person, payload.get("bots"), game.MAX_PLAYERS)
            case "invite":
                invites.send(doc, person, payload.get("who"), game.MAX_PLAYERS, STORE)
            case "start":
                game.start(doc, person)
            case "act":
                if payload.get("version") != doc["version"]:
                    # The table moved on since this person last looked: show them, don't guess
                    return answer(doc, person) | {"conflict": True} | rooms.agent_wait(doc)
                money.check_open(doc)
                game.act(doc, person, payload.get("action"))
            case "next":
                money.check_open(doc)
                game.advance(doc, payload)
            case "again":
                game.play_again(doc, payload.get("games_played"))
            case _:
                raise ValueError("Unknown request")
        money.settle(doc)

        # Decisions made in this request are filed separately, so the game document stays small
        decisions: list[rooms.Doc] = doc["record"]
        first_sequence: int = doc["decisions"]
        doc["record"] = []
        doc["decisions"] = first_sequence + len(decisions)

        if json.dumps(doc, sort_keys=True) == before:
            if op == "state" and payload.get("version") == doc["version"]:
                return {"unchanged": True} | rooms.agent_wait(doc)
            return result | answer(doc, person) | rooms.agent_wait(doc)

        money.touch(doc)
        if save(json.loads(before), doc):
            for offset, decision in enumerate(decisions):
                STORE.log(doc["id"], first_sequence + offset, decision, doc["expires"])
            return result | answer(doc, person) | rooms.agent_wait(doc)

    raise ValueError("The game is busy. Try again.")


APIS: dict[str, Callable[[object], dict[str, Any]]] = {
    "api/advise": advise,
    "api/game": game_api,
    "api/account": account_api,
    "api/words": lambda payload: word_sets.api(STORE, payload),
    "api/invites": invites_api,
}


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

    if method == "GET" and route in PAGES:
        return respond(200, PAGES[route] if path.endswith("/") else ADD_SLASH, HTML)

    if method == "GET" and route in ASSETS:
        body, content_type = ASSETS[route]
        if route == "assets/accounts.js" and not STORE.keeps_accounts:
            body = body.replace("const KEEPS_ACCOUNTS = true;", "const KEEPS_ACCOUNTS = false;")
        return respond(200, body, content_type)

    if method == "POST" and route in APIS:
        raw: str = event.get("body") or ""
        try:
            if event.get("isBase64Encoded"):
                raw = base64.b64decode(raw).decode("utf-8")
            if len(raw) > MAX_BODY_BYTES[route]:
                raise ValueError("Request too large")
            payload: object = json.loads(raw)
            return respond_json(200, APIS[route](payload))
        except (ValueError, KeyError, TypeError) as error:
            return respond_json(400, {"error": str(error)})

    return respond(404, "Not found", "text/plain")
