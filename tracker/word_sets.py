"""The sets of words that Codenames can be played with.

One comes with the game, and is the only one that agents can play with. People can import others as
JSON, and then everyone can play with them:

    {"name": "Christmas", "words": ["Holly", "Sleigh", "Loch Ness", ...]}

A list of several sets in that form works too. Importing a set with a name that is taken replaces
the old one, once whoever is importing it has said so. A game keeps its own copy of its words, so
that never changes a game that has been created.
"""

from typing import Any

import codenames
from rooms import Doc, GameError

FEWEST_WORDS: int = codenames.BOARD_SIZE
MOST_WORDS: int = 2000
MOST_SETS: int = 100
MAX_NAME_LENGTH: int = 30
# What fits on a card, and what fits on one line of it
MAX_CARD_LENGTH: int = 20
MAX_LINE_LENGTH: int = 12
SHAPE: str = 'A set looks like this: {"name": "Christmas", "words": ["Holly", "Sleigh"]}'


def tidy(text: str) -> str:
    return " ".join(text.split())


def fits(card: str) -> bool:
    """Whether a word can go on a card."""
    return (
        card.isprintable()
        and any(letter.isalnum() for letter in card)
        and len(card) <= MAX_CARD_LENGTH
        and all(len(line) <= MAX_LINE_LENGTH for line in card.split())
    )


def read_set(data: object) -> Doc:
    """Check a set that somebody is importing. Words that don't fit on a card are left out, and
    ones that are repeated only count once."""
    if not isinstance(data, dict):
        raise GameError(SHAPE)
    name, words = data.get("name"), data.get("words")
    if not isinstance(name, str) or not tidy(name) or not isinstance(words, list):
        raise GameError(SHAPE)
    name = tidy(name)
    if len(name) > MAX_NAME_LENGTH or not name.isprintable():
        raise GameError(f"The name of a set can have at most {MAX_NAME_LENGTH} characters")
    if name.casefold() == codenames.ORIGINAL["name"].casefold():
        raise GameError(f"{name} is the set that comes with the game. Choose another name")
    if not all(isinstance(word, str) for word in words):
        raise GameError(f"Everything in the words of {name} has to be in quotes")
    if len(words) > MOST_WORDS:
        raise GameError(f"A set can have at most {MOST_WORDS} words")

    kept: dict[str, str] = {}
    left_out: list[str] = []
    for word in filter(None, map(tidy, words)):
        if fits(word):
            kept.setdefault(word.casefold(), word)
        else:
            left_out.append(word)
    if len(kept) < FEWEST_WORDS:
        short: str = f"{name} has {len(kept)} different words that fit on a card"
        raise GameError(f"{short}. A game needs at least {FEWEST_WORDS}")
    return {"name": name, "words": list(kept.values()), "left_out": left_out}


def for_new_game(store: Any, name: object) -> Doc:
    """The words in a set, and whether agents can play with them."""
    if name is None or name == codenames.ORIGINAL["name"]:
        return {"words": codenames.ORIGINAL["words"], "agents": True}
    found: list[str] | None = (
        store.word_set(name) if store.keeps_accounts and isinstance(name, str) else None
    )
    if found is None:
        raise GameError("That set of words has gone. Choose another")
    return {"words": found, "agents": False}


def every_set(store: Any) -> list[Doc]:
    original: Doc = codenames.ORIGINAL
    found: list[Doc] = [
        {"name": original["name"], "count": len(original["words"]), "imported": False}
    ]
    if store.keeps_accounts:
        found += [
            {"name": name, "count": count, "imported": True} for name, count in store.word_sets()
        ]
    return found


def import_sets(store: Any, payload: Doc) -> Doc:
    """Save new sets, or none of them if there is anything wrong. If any would replace one that is
    there, ask first."""
    data, replace = payload.get("sets"), payload.get("replace", False)
    found: list[Doc] = [read_set(each) for each in (data if isinstance(data, list) else [data])]
    names: list[str] = [each["name"].casefold() for each in found]
    if not found:
        raise GameError(SHAPE)
    if len(set(names)) < len(names):
        raise GameError("Two of those sets have the same name")
    there: dict[str, str] = {name.casefold(): name for name, _ in store.word_sets()}
    taken: list[str] = [there[name] for name in names if name in there]
    if taken and replace is not True:
        return {"taken": taken}
    if len(there | dict.fromkeys(names)) > MOST_SETS:
        raise GameError(f"There can be at most {MOST_SETS} sets. Remove one first")
    store.save_word_sets({each["name"]: each["words"] for each in found})
    return {
        "added": [
            {
                "name": each["name"],
                "count": len(each["words"]),
                "left_out": each["left_out"],
            }
            for each in found
        ]
    }


def api(store: Any, payload: object) -> Doc:
    """Answer a request about sets of words. Every answer lists them all."""
    if not isinstance(payload, dict):
        raise GameError("Expected a JSON object")
    op: object = payload.get("op")
    if op not in ("list", "import", "remove"):
        raise GameError("Unknown request")
    if op != "list" and not store.keeps_accounts:
        raise GameError("This site has nowhere to keep more words")
    result: Doc = {}
    if op == "import":
        result = import_sets(store, payload)
    elif op == "remove":
        name: object = payload.get("name")
        if not isinstance(name, str) or not store.remove_word_set(name):
            raise GameError("That set of words has already gone")
    return result | {"sets": every_set(store)}
