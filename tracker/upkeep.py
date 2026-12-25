"""What the site does by itself when it runs on your own machine: gives back the money in games that
nobody finished, checks everyone's balances once a day, and copies the database somewhere safe."""

import json
import time
from datetime import date
from pathlib import Path

import accounts
import handler
import money

BACKUPS_KEPT: int = 30


def tidy() -> None:
    """Close games for money that have been left, and delete old games. Opening a game does the
    first of these too, but nobody may ever open it again."""
    for doc in handler.STORE.open_money_games():
        before = json.loads(json.dumps(doc))
        if doc["expires"] < time.time():
            money.close(doc)
        if money.close_if_abandoned(doc):
            handler.save(before, doc)
    handler.STORE.forget_expired()


def check() -> None:
    """Work out every account again from the history. The site shows any problem on its page of
    everyone's balances, and changes nothing by itself."""
    handler.PROBLEMS[:] = accounts.problems(handler.STORE)
    for problem in handler.PROBLEMS:
        print(json.dumps({"problem": problem}))


def back_up(folder: Path, today: date) -> None:
    """Keep one copy of the database for each of the last few days."""
    folder.mkdir(parents=True, exist_ok=True)
    copy: Path = folder / f"games-{today.isoformat()}.db"
    if not copy.exists():
        handler.STORE.back_up(copy)
    for old in sorted(folder.glob("games-????-??-??.db"))[:-BACKUPS_KEPT]:
        old.unlink()
