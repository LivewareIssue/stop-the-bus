"""Playing for money: what everyone in a game has paid so far, and who gets the pot.

The games know nothing about this. After every request the handler asks this module to look at
the game's document and work out the money from what has happened in it. All amounts are whole
pennies.

Nobody's balance is kept here. `entries` says what a request adds to people's accounts, and the
store saves that together with the game (see `accounts.py` and `store.py`).

A game played for money has a `money` entry in its document:

- `prices` is what this game charges for each thing, as its host chose.
- `agents` says whether agents play for money too. The bank pays for them if they do.
- `past` holds the result of every finished game.
- `moved` is when anything last happened, and `closed` is set once a game has been abandoned, or
  the host has ended it.
"""

import time
from typing import Any

import blob
from rooms import Doc, GameError

# What each game charges for, and the price of each unless the host changes it. The new game screens
# offer the same prices, in `room.js`
PRICES: dict[str, dict[str, int]] = {
    "sevens": {"start": 10, "knock": 5},
    "blob": {"start": 20, "blob": 5},
    "trumps": {"hand": 10},
    "stopbus": {"life": 20},
    "whist": {"start": 20},
}
# Prices go up and down in steps of 5p, which is also the lowest
PRICE_STEP: int = 5
HIGHEST_PRICE: int = 100

# A game nobody has touched for this long is over, and everyone gets their money back
ABANDONED_AFTER_SECONDS: int = 24 * 60 * 60

# What was paid for, how many of them, and what they came to
type Cost = tuple[str, int, int]


# --- sitting down ---


def choose_prices(kind: str, chosen: object) -> dict[str, int]:
    """What a new game charges: the usual prices, apart from any its host changed."""
    usual: dict[str, int] = PRICES[kind]
    if not isinstance(chosen, dict) or not chosen.keys() <= usual.keys():
        raise GameError("Those prices are not for this game")
    for price in chosen.values():
        if not isinstance(price, int) or price not in range(
            PRICE_STEP, HIGHEST_PRICE + 1, PRICE_STEP
        ):
            raise GameError(f"A price goes up in steps of {PRICE_STEP}p, to £1 at most")
    return usual | chosen


def set_up(doc: Doc, settings: Doc) -> None:
    """Note whether a new game is for money, as its host chose."""
    on, agents = settings.get("money", False), settings.get("agents_pay", False)
    if not isinstance(on, bool) or not isinstance(agents, bool):
        raise GameError("Each choice about money must be true or false")
    if not on:
        doc["money"] = None
        return
    if doc["kind"] not in PRICES:
        raise GameError("This game can’t be played for money")
    prices: dict[str, int] = choose_prices(doc["kind"], settings.get("prices", {}))
    doc["money"] = {"prices": prices, "agents": agents, "past": [], "moved": 0, "closed": False}


def account_for(doc: Doc, request: Doc, store: Any) -> Doc | None:
    """The account someone is about to play with. Only games for money need one."""
    if not doc.get("money"):
        return None
    if not store.keeps_accounts:
        raise GameError("This site does not keep accounts, so its games can’t be for money")
    who: object = request.get("account")
    account: Doc | None = store.standing(who) if isinstance(who, str) else None
    if account is None:
        raise GameError("This game is for money, so log in to an account first")
    if any(info.get("account") == account["id"] for info in doc["people"]):
        raise GameError("That account is already in this game")
    return account


# --- what it costs ---


def costs(doc: Doc, seat: int) -> list[Cost]:
    """Everything a seat has had to pay for in the current game."""
    match doc["kind"]:
        case "sevens":
            counts: dict[str, int] = {"start": 1, "knock": doc["knocks"][seat]}
        case "blob":
            counts = {"start": 1, "blob": blob.total_blobs(doc)[seat]}
        case "trumps":
            counts = {"hand": doc["hands_in"][seat]}
        case "whist":
            counts = {"start": 1}
        case _:
            counts = {"life": doc["starting_lives"]}
    prices: dict[str, int] = doc["money"]["prices"]
    return [(what, count, count * prices[what]) for what, count in counts.items() if count]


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
    if doc["kind"] in ("blob", "whist"):  # More than one player can win these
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
    agents: list[int] = [n for n, seat in enumerate(doc["seats"]) if seat["kind"] == "bot"]
    doc["money"]["past"].append(
        {
            "game": number,
            "at": int(time.time()),
            "pot": pot(doc),
            "winners": [] if won is None else list(won),
            "refunded": won is None,
            "people": people,
            "agents": len(agents),
            "agents_paid": sum(total(costs(doc, n)) for n in agents if plays_for_money(doc, n)),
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


# --- what goes in people's accounts ---


def in_play(doc: Doc) -> bool:
    """Whether a game for money is being played now."""
    book: Doc | None = doc.get("money")
    return bool(book) and not book["closed"] and doc["phase"] not in ("lobby", "game_over")


def ledger(doc: Doc) -> dict[tuple[str, int], tuple[list[Cost], Doc | None]]:
    """What each account has paid for in each game played in this room, and the result of those
    that have finished."""
    found: dict[tuple[str, int], tuple[list[Cost], Doc | None]] = {}
    for result in doc["money"]["past"] if doc.get("money") else []:
        for info, person in zip(doc["people"], result["people"], strict=True):
            found[info["account"], result["game"]] = person["paid"], result | person
    if in_play(doc):
        for info in doc["people"]:
            found[info["account"], doc["games_played"] + 1] = costs(doc, info["seat"]), None
    return found


def entries(before: Doc, after: Doc) -> list[Doc]:
    """What a request that changed a game adds to the history of the people in it. `accounts.py`
    describes the entries."""
    was: dict[tuple[str, int], tuple[list[Cost], Doc | None]] = ledger(before)
    added: list[Doc] = []
    for (who, number), (paid, result) in ledger(after).items():
        paid_before, result_before = was.get((who, number), ([], None))
        if result_before:
            continue
        about: Doc = {"who": who, "game": after["id"], "n": number, "kind": after["kind"]}
        about["at"] = int(time.time() * 1000)
        had: dict[str, tuple[int, int]] = {what: (n, amount) for what, n, amount in paid_before}
        for what, count, amount in paid:
            count_before, amount_before = had.get(what, (0, 0))
            if amount > amount_before:
                new: Doc = {"count": count - count_before, "amount": amount - amount_before}
                added.append({"t": "paid", "what": what} | about | new)
        if result:
            kept: tuple[str, ...] = ("won", "pot", "refunded", "agents", "agents_paid")
            everyone = zip(after["people"], result["people"], strict=True)
            players: dict[str, int] = {
                info["account"]: person["won"] - total(person["paid"]) for info, person in everyone
            }
            ending: Doc = {name: result[name] for name in kept} | {"players": players}
            added.append({"t": "ended"} | about | ending)
    return added


# --- what one person is told ---


def statement(doc: Doc, person: int) -> Doc:
    """The money side of an answer: the pot, and what this person has paid and won. Empty for a
    game without money."""
    book: Doc | None = doc.get("money")
    if not book:
        return {}
    playing: bool = in_play(doc)
    info: Doc = doc["people"][person]
    return {
        "money": {
            "account": info["account"],
            "prices": book["prices"],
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
