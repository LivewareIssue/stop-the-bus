"""People's accounts: their name, avatar and money, for sites that keep them in a database.

What is kept is a history: one list of everything that has happened, which is only ever added to.
Balances, loans and results are all worked out from it. Each entry has a type `t`, the id of the
account it is about, `who`, and when it happened, `at`, in milliseconds:

- `account`, with a `name`: somebody created an account
- `name`, with a `name`: they changed their name
- `look`, with a `look`: they changed their avatar
- `loan`, with an `amount` and `why`: the bank lent them money, to "start" with or for "more". One
  for more also has the `game`, `n` and `kind` that needed it
- `repay`, with an `amount`: they paid some back
- `paid`, with `game`, `n`, `kind`, `what`, `count` and `amount`: a game cost them something
- `ended`, with `game`, `n`, `kind`, `won`, `pot` and `refunded`: a game ended. It also says who
  was in it: `players` has what each account gained or lost, `agents` is how many agents sat in,
  and `agents_paid` is what they put in the pot

`n` counts the games played in one room. Amounts are whole pennies. This is all that is kept of a
game for good: its cards and moves are not.

`store.py` also keeps everyone's standing, which is where the history leaves them, so that it can
be read quickly. It is only a copy: `problems` checks it against the history.
"""

import re
import secrets
import time
from collections.abc import Iterable, Iterator
from typing import Any

from rooms import MAX_NAME_LENGTH, Doc, GameError, clean_look, clean_name

# The starting loan, and every loan after it
LOAN: int = 500
# What the end of a game says about it. Accounts copied from a phone don't have the last three
RESULT: tuple[str, ...] = ("won", "pot", "refunded", "at", "players", "agents", "agents_paid")
STANDING: tuple[str, ...] = ("id", "name", "look", "balance", "owed", "overall")

# What an entry copied from a phone may hold, besides `t`, `who` and `at`
COPIED: dict[str, dict[str, type]] = {
    "account": {"name": str},
    "name": {"name": str},
    "look": {"look": dict},
    "loan": {"amount": int, "why": str},
    "repay": {"amount": int},
    "paid": {"game": str, "n": int, "kind": str, "what": str, "count": int, "amount": int},
    "ended": {"game": str, "n": int, "kind": str, "won": int, "pot": int, "refunded": bool},
}
KINDS: tuple[str, ...] = ("stopbus", "trumps", "sevens", "blob", "whist")
ACCOUNT_ID: re.Pattern[str] = re.compile(r"[A-Za-z0-9-]{8,40}")
WORD: re.Pattern[str] = re.compile(r"[A-Za-z0-9_-]{1,40}")
MOST_PENNIES: int = 10_000_000
MOST_COPIED: int = 20_000
LATEST: int = 10**14


def now() -> int:
    return int(time.time() * 1000)


# --- working out where someone stands ---


def new_person(entry: Doc) -> Doc:
    person: Doc = {"id": entry["who"], "name": entry["name"], "look": None}
    return person | {"balance": 0, "owed": 0, "overall": 0, "loans": [], "games": []}


def apply(person: Doc, entry: Doc) -> None:
    """Add one entry of somebody's history to their account."""
    match entry["t"]:
        case "name":
            person["name"] = entry["name"]
        case "look":
            person["look"] = entry["look"]
        case "loan" | "repay":
            lent: bool = entry["t"] == "loan"
            amount: int = entry["amount"] if lent else -entry["amount"]
            person["balance"] += amount
            person["owed"] += amount
            loan: Doc = {"why": entry["why"] if lent else "repay", "kind": entry.get("kind")}
            person["loans"].append(
                loan | {"amount": amount, "owed": person["owed"], "at": entry["at"]}
            )
        case "paid":
            game: Doc = game_of(person, entry)
            had: Doc = game["paid"].setdefault(entry["what"], {"count": 0, "amount": 0})
            had["count"] += entry["count"]
            had["amount"] += entry["amount"]
            game["cost"] += entry["amount"]
            person["balance"] -= entry["amount"]
        case "ended":
            result: Doc = {name: entry[name] for name in RESULT if name in entry}
            game_of(person, entry).update(result, ended=True)
            person["balance"] += entry["won"]
    person["overall"] = person["balance"] - person["owed"]


def game_of(person: Doc, entry: Doc) -> Doc:
    """The game an entry is about, which starts with the first thing paid for in it."""
    for game in reversed(person["games"]):
        if game["id"] == entry["game"] and game["n"] == entry["n"]:
            return game
    game = {"id": entry["game"], "n": entry["n"], "kind": entry["kind"], "at": entry["at"]}
    game |= {"paid": {}, "cost": 0, "won": 0, "pot": 0, "ended": False, "refunded": False}
    game |= {"players": {}, "agents": 0, "agents_paid": 0}
    person["games"].append(game)
    return game


def rebuild(history: Iterable[Doc]) -> dict[str, Doc]:
    """Everyone's account, worked out from nothing but the history."""
    people: dict[str, Doc] = {}
    for entry in history:
        if entry["t"] == "account":
            people[entry["who"]] = new_person(entry)
        else:
            apply(people[entry["who"]], entry)
    return people


def standing(person: Doc) -> Doc:
    return {name: person[name] for name in STANDING}


def with_loans(person: Doc, entry: Doc) -> Iterator[Doc]:
    """An entry, after any loans the bank has to make first. Nobody's balance goes below zero."""
    if entry["t"] == "repay" and entry["amount"] > min(person["balance"], person["owed"]):
        raise GameError("You can’t repay that much")
    if entry["t"] == "paid":
        short: int = entry["amount"] - person["balance"]
        loan: Doc = {"t": "loan", "who": entry["who"], "amount": LOAN, "why": "more"}
        loan |= {name: entry[name] for name in ("kind", "game", "n", "at")}
        for _ in range(0, short, LOAN):
            yield loan
    yield entry


def problems(store: Any) -> list[str]:
    """Work everything out again from the history, and describe any account that differs from
    what the site has been showing."""
    people: dict[str, Doc] = rebuild(store.history())
    shown: dict[str, Doc] = {person["id"]: person for person in store.everyone()}
    found: list[str] = []
    for who in sorted(people.keys() | shown.keys()):
        if who not in people or who not in shown:
            where: str = "history" if who not in people else "list of accounts"
            found.append(f"Account {who} is missing from the {where}")
            continue
        right: Doc = standing(people[who])
        for name in STANDING:
            if shown[who][name] != right[name]:
                shows = f"{name} is {shown[who][name]!r}"
                found.append(f"{right['name']}: {shows}, but the history says {right[name]!r}")
    return found + games_that_do_not_add_up(people)


def games_that_do_not_add_up(people: dict[str, Doc]) -> list[str]:
    """Compare what each player's history says about a game with the others', and with the pot."""
    played: dict[tuple[str, int], dict[str, Doc]] = {}
    for who, person in people.items():
        for game in person["games"]:
            if game["players"]:
                played.setdefault((game["id"], game["n"]), {})[who] = game

    found: list[str] = []
    for (game_id, number), games in played.items():
        first: Doc = next(iter(games.values()))
        shared: tuple[str, ...] = ("kind", "pot", "refunded", "players", "agents", "agents_paid")
        changes = {who: game["won"] - game["cost"] for who, game in games.items()}
        put_in: int = sum(game["cost"] for game in games.values()) + first["agents_paid"]
        if (
            any(game[name] != first[name] for game in games.values() for name in shared)
            or changes != first["players"]
            or put_in != first["pot"]
            or sum(game["won"] for game in games.values()) > first["pot"]
            or (first["refunded"] and any(changes.values()))
        ):
            found.append(f"Game {number} of {first['kind']} in {game_id} does not add up")
    return found


def with_names(games: list[Doc], who: str, store: Any) -> list[Doc]:
    """Somebody's games, with the names of the other people in each and what they gained or lost."""
    names: dict[str, str] = {person["id"]: person["name"] for person in store.everyone()}
    return [
        game
        | {
            "players": [
                {"name": names[other], "change": change}
                for other, change in game["players"].items()
                if other != who and other in names
            ]
        }
        for game in games
    ]


# --- what people can do ---


def tidy_name(name: object) -> str:
    tidy: str = clean_name(name, "")
    if not tidy:
        raise GameError("Type a name first")
    return tidy


def look_from(payload: Doc) -> Doc:
    look: Doc | None = clean_look(payload.get("look"))
    if look is None:
        raise GameError("That avatar can’t be saved")
    return look


def person_in(store: Any, who: object) -> Doc:
    """Somebody's standing, if there is such an account."""
    found: Doc | None = store.standing(who) if isinstance(who, str) else None
    if found is None:
        raise GameError("That account does not exist")
    return found


def create(store: Any, payload: Doc) -> str:
    who, at = secrets.token_hex(12), now()
    store.record(
        [
            {"t": "account", "who": who, "name": tidy_name(payload.get("name")), "at": at},
            {"t": "look", "who": who, "look": look_from(payload), "at": at},
            {"t": "loan", "who": who, "amount": LOAN, "why": "start", "at": at},
        ]
    )
    return who


def before_blob(store: Any, asking: object) -> dict[str, Doc]:
    """The accounts of everyone in the middle of a game of Blob for money, as they were before it.
    Otherwise their balances would give away the scores, which are a surprise. People can still
    see their own."""
    playing: dict[str, set[tuple[str, int]]] = {}
    for doc in store.open_money_games():
        if doc["kind"] == "blob":
            for info in doc["people"]:
                games = playing.setdefault(info["account"], set())
                games.add((doc["id"], doc["games_played"] + 1))
    return {
        who: rebuild(e for e in store.history(who) if (e.get("game"), e.get("n")) not in games)[who]
        for who, games in playing.items()
        if who != asking
    }


def api(store: Any, payload: object) -> Doc:
    """Read or change an account. `me` is whoever is asking. There are no passwords, so the site
    takes their word for it."""
    if not isinstance(payload, dict):
        raise ValueError("Expected a JSON object")

    me: object = payload.get("me")
    match payload.get("op"):
        case "everyone":
            hidden: dict[str, Doc] = before_blob(store, me)
            people: list[Doc] = [
                standing(hidden.get(person["id"], person)) for person in store.everyone()
            ]
            return {"people": people}
        case "standing":
            return {"person": person_in(store, me)}
        case "person":
            who: str = person_in(store, payload.get("who"))["id"]
            person: Doc = before_blob(store, me).get(who) or rebuild(store.history(who))[who]
            shown: Doc = standing(person) | {"loans": person["loans"]}
            if who == me:
                shown["games"] = with_names(person["games"], who, store)
            return {"person": shown}
        case "create":
            return {"person": person_in(store, create(store, payload))}
        case "copy":
            return copy_history(store, payload.get("history"))
        case "rename":
            entry: Doc = {"t": "name", "name": tidy_name(payload.get("name"))}
        case "look":
            entry = {"t": "look", "look": look_from(payload)}
        case "repay":
            amount: object = payload.get("amount")
            if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
                raise GameError("You can’t repay that much")
            entry = {"t": "repay", "amount": amount}
        case _:
            raise ValueError("Unknown request")

    account: Doc = person_in(store, me)
    if entry.get("name") != account["name"]:
        store.record([entry | {"who": account["id"], "at": now()}])
    return {"person": person_in(store, me)}


# --- accounts made before there was a database, which each phone kept for itself ---


def clean_entry(entry: object) -> Doc:
    """One entry of a phone's history, with nothing in it that should not be there."""
    kind: object = entry.get("t") if isinstance(entry, dict) else None
    if not isinstance(entry, dict) or kind not in COPIED:
        raise GameError("That history can’t be read")
    parts: dict[str, type] = {"who": str, "at": int} | COPIED[str(kind)]
    for name, wanted in parts.items():
        value: object = entry.get(name)
        if type(value) is not wanted:
            raise GameError("That history can’t be read")
        if isinstance(value, int) and not 0 <= value <= (LATEST if name == "at" else MOST_PENNIES):
            raise GameError("That history can’t be read")
        if isinstance(value, str) and name != "name" and not WORD.fullmatch(value):
            raise GameError("That history can’t be read")
    clean: Doc = {"t": kind} | {name: entry[name] for name in parts}
    if entry.get("kind") is not None:
        clean["kind"] = entry["kind"]
    if clean.get("kind", KINDS[0]) not in KINDS or not ACCOUNT_ID.fullmatch(clean["who"]):
        raise GameError("That history can’t be read")
    if "name" in clean:
        clean["name"] = tidy_name(clean["name"])
    if "look" in clean:
        clean["look"] = look_from(clean)
    return clean


def copy_history(store: Any, history: object) -> Doc:
    """Copy in the accounts a phone kept for itself. Those already here are left as they are, so
    doing it twice changes nothing. Answers with any names that had to change."""
    if not isinstance(history, list) or len(history) > MOST_COPIED:
        raise GameError("That history can’t be read")
    entries: list[Doc] = [clean_entry(entry) for entry in history]
    created: list[str] = [entry["who"] for entry in entries if entry["t"] == "account"]
    if len(set(created)) != len(created):
        raise GameError("That history can’t be read")
    # The phone ignores entries about accounts it doesn't know, so this does as well
    new: set[str] = {who for who in created if store.standing(who) is None}
    seen: set[str] = set()
    kept: list[Doc] = []
    for entry in entries:
        if entry["t"] == "account":
            seen.add(entry["who"])
        if entry["who"] in new & seen:
            kept.append(entry)

    people: dict[str, Doc] = rebuild(kept)
    names: dict[str, str] = {}
    taken: set[str] = {person["name"].casefold() for person in store.everyone()}
    refunds: list[Doc] = []
    for who, person in people.items():
        names[who] = free_name(person["name"], taken)
        taken.add(names[who].casefold())
        for game in person["games"]:
            if not game["ended"]:  # It was on a server that has gone, so the money goes back
                about: Doc = {"who": who, "game": game["id"], "n": game["n"], "kind": game["kind"]}
                back: Doc = {"won": game["cost"], "pot": 0, "refunded": True, "at": now()}
                refunds.append({"t": "ended"} | about | back)

    # Only the name each of them ended up with has to be free, so they start with that one
    kept = [
        entry | {"name": names[entry["who"]]} if entry["t"] == "account" else entry
        for entry in kept
        if entry["t"] != "name"
    ]
    store.record(kept + refunds)
    renamed: list[Doc] = [
        {"was": people[who]["name"], "now": name}
        for who, name in names.items()
        if name != people[who]["name"]
    ]
    return {"copied": len(people), "renamed": renamed}


def free_name(name: str, taken: set[str]) -> str:
    """The name, with a number after it if somebody already has it."""
    free, number = name, 2
    while free.casefold() in taken:
        free = f"{name[: MAX_NAME_LENGTH - 3].rstrip()} {number}"
        number += 1
    return free
