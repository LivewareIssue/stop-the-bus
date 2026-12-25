"""Playing for pretend money: what everyone in a game has paid so far, and who gets the pot.

The games know nothing about this. After every request the handler asks this module to look at
the game's document and work out the money from what has happened in it. All amounts are whole
pennies.

Nobody's balance is kept here. Each answer tells a person's browser what their own seat has paid
and won, and the browser keeps their account (see `accounts.js`, and TODO.md for the plan to
move accounts into a database).

A game played for money has a `money` entry in its document:

- `agents` says whether agents play for money too. The bank pays for them if they do.
- `past` holds the result of every finished game, so a phone that was closed when a game ended
  can still find out what it won.
- `moved` is when anything last happened, and `closed` is set once a game has been abandoned, or
  the host has ended it.
"""

import re
import time

import blob
from rooms import Doc, GameError

# What each game costs. The new game screens describe these in `room.js`
SEVENS_START: int = 10
SEVENS_KNOCK: int = 5
BLOB_START: int = 20
BLOB_EACH: int = 5
TRUMPS_HAND: int = 10
STOPBUS_LIFE: int = 20

# A game nobody has touched for this long is over, and everyone gets their money back
ABANDONED_AFTER_SECONDS: int = 24 * 60 * 60

# The browser makes up an account's id when it creates the account
ACCOUNT_ID: re.Pattern[str] = re.compile(r"[A-Za-z0-9-]{8,40}")

# What was paid for, how many of them, and what they came to
type Cost = tuple[str, int, int]


# --- sitting down ---


def set_up(doc: Doc, settings: Doc) -> None:
    """Note whether a new game is for money, as its host chose."""
    on, agents = settings.get("money", False), settings.get("agents_pay", False)
    if not isinstance(on, bool) or not isinstance(agents, bool):
        raise GameError("Each choice about money must be true or false")
    doc["money"] = {"agents": agents, "past": [], "moved": 0, "closed": False} if on else None


def account_for(doc: Doc, request: Doc) -> str | None:
    """The account someone is about to play with. Only games for money need one."""
    if not doc.get("money"):
        return None
    account: object = request.get("account")
    if not isinstance(account, str) or not ACCOUNT_ID.fullmatch(account):
        raise GameError("This game is for money, so log in to an account first")
    if any(info.get("account") == account for info in doc["people"]):
        raise GameError("That account is already in this game")
    return account


# --- what it costs ---


def costs(doc: Doc, seat: int) -> list[Cost]:
    """Everything a seat has had to pay for in the current game."""
    match doc["kind"]:
        case "sevens":
            knocks: int = doc["knocks"][seat]
            paid: list[Cost] = [
                ("start", 1, SEVENS_START),
                ("knock", knocks, knocks * SEVENS_KNOCK),
            ]
        case "blob":
            blobs: int = blob.total_blobs(doc)[seat]
            paid = [("start", 1, BLOB_START), ("blob", blobs, blobs * BLOB_EACH)]
        case "trumps":
            hands: int = doc["hands_in"][seat]
            paid = [("hand", hands, hands * TRUMPS_HAND)]
        case _:
            lives: int = doc["starting_lives"]
            paid = [("life", lives, lives * STOPBUS_LIFE)]
    return [cost for cost in paid if cost[1]]


def total(paid: list[Cost]) -> int:
    return sum(amount for _, _, amount in paid)


def plays_for_money(doc: Doc, seat: int) -> bool:
    return doc["seats"][seat]["kind"] == "human" or doc["money"]["agents"]


def pot(doc: Doc) -> int:
    seats = range(len(doc["seats"]))
    return sum(total(costs(doc, seat)) for seat in seats if plays_for_money(doc, seat))


# --- who gets it ---


def winners(doc: Doc) -> list[int]:
    """The seats that won. An agent that outlives every person in Stop the Bus has won, even if
    more than one did."""
    if doc["kind"] == "blob":
        return list(doc["winners"])
    if doc["winner"] is not None:
        return [doc["winner"]]
    if doc["kind"] == "stopbus":
        return [seat for seat, lives in enumerate(doc["game"]["lives"]) if lives > 0]
    return []


def shares(doc: Doc) -> dict[int, int] | None:
    """What each winner gets, or None if the pot goes back to the people who paid into it. That
    happens when nobody won, or only agents that were not playing for money did. The bank keeps
    any pennies that do not divide equally."""
    sharing: list[int] = [seat for seat in winners(doc) if plays_for_money(doc, seat)]
    if not sharing:
        return None
    return dict.fromkeys(sharing, pot(doc) // len(sharing))


def file_result(doc: Doc, number: int, won: dict[int, int] | None) -> None:
    people: list[Doc] = []
    for info in doc["people"]:
        paid: list[Cost] = costs(doc, info["seat"])
        got: int = total(paid) if won is None else won.get(info["seat"], 0)
        people.append({"paid": paid, "won": got})
    doc["money"]["past"].append(
        {
            "game": number,
            "at": int(time.time()),
            "pot": pot(doc),
            "winners": [] if won is None else list(won),
            "refunded": won is None,
            "people": people,
        }
    )


def settle(doc: Doc) -> None:
    """Pay out a game that has just ended. Asking twice pays once."""
    book: Doc | None = doc.get("money")
    if not book or doc["phase"] != "game_over":
        return
    if not any(result["game"] == doc["games_played"] for result in book["past"]):
        file_result(doc, doc["games_played"], shares(doc))


def close(doc: Doc) -> None:
    """Give the money back if a game is being played. Asking twice gives it back once."""
    book: Doc | None = doc.get("money")
    if book and not book["closed"] and doc["phase"] not in ("lobby", "game_over"):
        file_result(doc, doc["games_played"] + 1, None)
        book["closed"] = True


def close_if_abandoned(doc: Doc) -> bool:
    """Give the money back if a game has been left for too long. Returns whether it is closed."""
    book: Doc | None = doc.get("money")
    if not book or doc["phase"] in ("lobby", "game_over"):
        return False
    if time.time() - book["moved"] > ABANDONED_AFTER_SECONDS:
        close(doc)
    return bool(book["closed"])


def touch(doc: Doc) -> None:
    """Note that something has just happened in the game."""
    if doc.get("money"):
        doc["money"]["moved"] = int(time.time())


# --- what one person is told ---


def statement(doc: Doc, person: int) -> Doc:
    """The money side of an answer: the pot, and what this person has paid and won. Empty for a
    game without money."""
    book: Doc | None = doc.get("money")
    if not book:
        return {}
    playing: bool = doc["phase"] not in ("lobby", "game_over") and not book["closed"]
    info: Doc = doc["people"][person]
    return {
        "money": {
            "account": info["account"],
            "agents": book["agents"],
            "closed": book["closed"],
            # The game being played now, if there is one
            "game": doc["games_played"] + 1 if playing else None,
            "pot": pot(doc) if playing else 0,
            "paid": costs(doc, info["seat"]) if playing else [],
            "past": [
                {key: value for key, value in result.items() if key != "people"}
                | result["people"][person]
                for result in book["past"]
            ],
        }
    }


def check_open(doc: Doc) -> None:
    """Stop anyone playing on in a game that has given its money back."""
    if doc.get("money") and doc["money"]["closed"]:
        raise GameError("This game closed after a day without a move")
