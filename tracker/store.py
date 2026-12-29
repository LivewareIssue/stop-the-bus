"""Where online games and people's accounts are kept between requests.

A game is one JSON document with a version number. Saving only succeeds if the stored version is
the one the request started from, so two people acting at the same moment cannot overwrite each
other: the slower request is told to look again.

Accounts are kept as a history, which `accounts.py` describes. A move that costs somebody money is
saved together with what it adds to the history, so that neither can happen without the other.
Only `SqliteStore` keeps accounts, and the sets of words that people import for Codenames. See
TODO.md for what the hosted site would need.
"""

import json
import os
import sqlite3
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

import accounts
from rooms import GameError

type Doc = dict[str, Any]


class Store(Protocol):
    # Whether people can have accounts, and so play for money
    keeps_accounts: bool

    def get(self, game_id: str) -> Doc | None: ...

    def create(self, doc: Doc) -> None: ...

    def update(self, doc: Doc, expected_version: int, entries: Sequence[Doc] = ()) -> bool: ...

    def log(self, game_id: str, sequence: int, entry: Doc, expires: int) -> None: ...


# `history` is the real record. `accounts` is where it leaves everyone, kept up to date with it
SCHEMA: str = """
CREATE TABLE IF NOT EXISTS games (
    id TEXT PRIMARY KEY, version INTEGER NOT NULL, expires INTEGER NOT NULL, doc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    game TEXT NOT NULL, sequence INTEGER NOT NULL, expires INTEGER NOT NULL, entry TEXT NOT NULL,
    PRIMARY KEY (game, sequence)
);
CREATE TABLE IF NOT EXISTS history (
    number INTEGER PRIMARY KEY AUTOINCREMENT, who TEXT NOT NULL, entry TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS history_of_one_person ON history (who, number);
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE, look TEXT NOT NULL,
    balance INTEGER NOT NULL, owed INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS word_sets (
    name_key TEXT PRIMARY KEY, name TEXT NOT NULL, count INTEGER NOT NULL, words TEXT NOT NULL
);
"""


class SqliteStore:
    """Keeps games and accounts in one file, for running on your own machine. Without a path it
    keeps them in memory, for tests."""

    keeps_accounts: bool = True

    def __init__(self, path: str | Path = ":memory:") -> None:
        # Without an isolation level, nothing is a transaction except what `_together` makes one
        self.db: sqlite3.Connection = sqlite3.connect(path, isolation_level=None)
        self.db.executescript(SCHEMA)

    @contextmanager
    def _together(self) -> Iterator[None]:
        """Save everything done inside, or none of it."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # --- games ---

    def get(self, game_id: str) -> Doc | None:
        row = self.db.execute("SELECT doc FROM games WHERE id = ?", (game_id,)).fetchone()
        return None if row is None else json.loads(row[0])

    def create(self, doc: Doc) -> None:
        values = (doc["id"], doc["version"], doc["expires"], compact(doc))
        self.db.execute("INSERT INTO games (id, version, expires, doc) VALUES (?, ?, ?, ?)", values)

    def update(self, doc: Doc, expected_version: int, entries: Sequence[Doc] = ()) -> bool:
        with self._together():
            saved = self.db.execute(
                "UPDATE games SET version = ?, expires = ?, doc = ? WHERE id = ? AND version = ?",
                (doc["version"], doc["expires"], compact(doc), doc["id"], expected_version),
            )
            if not saved.rowcount:
                return False
            self._add(entries)
        return True

    def log(self, game_id: str, sequence: int, entry: Doc, expires: int) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO decisions (game, sequence, expires, entry) VALUES (?, ?, ?, ?)",
            (game_id, sequence, expires, compact(entry)),
        )

    def decisions(self, game_id: str) -> list[Doc]:
        rows = self.db.execute(
            "SELECT entry FROM decisions WHERE game = ? ORDER BY sequence", (game_id,)
        )
        return [json.loads(entry) for (entry,) in rows]

    def open_money_games(self) -> list[Doc]:
        """Every game being played for money now."""
        rows = self.db.execute(
            "SELECT doc FROM games WHERE doc ->> '$.money' IS NOT NULL"
            " AND NOT doc ->> '$.money.closed' AND doc ->> '$.phase' NOT IN ('lobby', 'game_over')"
        )
        return [json.loads(doc) for (doc,) in rows]

    def invitations(self, who: str) -> list[Doc]:
        """Every waiting room somebody has been invited to and hasn't answered, newest first."""
        rows = self.db.execute(
            "SELECT doc FROM games WHERE doc ->> '$.phase' = 'lobby' AND expires >= ?"
            " AND NOT coalesce(doc ->> '$.ended', 0) AND EXISTS (SELECT 1 FROM"
            " json_each(doc, '$.invites') WHERE key = ? AND NOT value ->> '$.declined')"
            " ORDER BY rowid DESC",
            (int(time.time()), who),
        )
        return [json.loads(doc) for (doc,) in rows]

    def forget_expired(self) -> None:
        """Delete old games. What they did to people's money stays in the history."""
        with self._together():
            for table in ("games", "decisions"):
                self.db.execute(f"DELETE FROM {table} WHERE expires < ?", (int(time.time()),))

    # --- accounts ---

    def standing(self, who: str) -> Doc | None:
        return next(self._standings("WHERE id = ?", (who,)), None)

    def everyone(self) -> list[Doc]:
        return list(self._standings("ORDER BY name_key"))

    def _standings(self, which: str, values: tuple[str, ...] = ()) -> Iterator[Doc]:
        for who, name, look, balance, owed in self.db.execute(
            f"SELECT id, name, look, balance, owed FROM accounts {which}", values
        ):
            person: Doc = {"id": who, "name": name, "look": json.loads(look)}
            yield person | {"balance": balance, "owed": owed, "overall": balance - owed}

    def history(self, who: str | None = None) -> list[Doc]:
        """Everything that has happened, in order, or everything about one person."""
        which, values = ("", ()) if who is None else ("WHERE who = ?", (who,))
        rows = self.db.execute(f"SELECT entry FROM history {which} ORDER BY number", values)
        return [json.loads(entry) for (entry,) in rows]

    def record(self, entries: Sequence[Doc]) -> None:
        """Add to the history, and bring the accounts it is about up to date."""
        with self._together():
            self._add(entries)

    def _add(self, entries: Sequence[Doc]) -> None:
        changed: dict[str, Doc] = {}
        added: list[Doc] = []
        for entry in entries:
            who: str = entry["who"]
            if entry["t"] == "account":
                changed[who] = accounts.new_person(entry)
                added.append(entry)
                continue
            if who not in changed:
                found: Doc | None = self.standing(who)
                if found is None:
                    raise GameError("That account does not exist")
                changed[who] = found | {"loans": [], "games": []}
            for step in accounts.with_loans(changed[who], entry):
                accounts.apply(changed[who], step)
                added.append(step)

        self.db.executemany(
            "INSERT INTO history (who, entry) VALUES (?, ?)",
            [(entry["who"], compact(entry)) for entry in added],
        )
        for who, person in changed.items():
            key: str = person["name"].casefold()
            clash = self.db.execute(
                "SELECT 1 FROM accounts WHERE name_key = ? AND id != ?", (key, who)
            )
            if clash.fetchone():
                raise GameError(f"There is already an account called {person['name']}")
            self.db.execute(
                "INSERT INTO accounts (id, name, name_key, look, balance, owed)"
                " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET"
                " name = excluded.name, name_key = excluded.name_key, look = excluded.look,"
                " balance = excluded.balance, owed = excluded.owed",
                (
                    who,
                    person["name"],
                    key,
                    compact(person["look"]),
                    person["balance"],
                    person["owed"],
                ),
            )

    # --- words for Codenames ---

    def word_sets(self) -> list[tuple[str, int]]:
        """The name of every set that has been imported, and how many words it has."""
        rows = self.db.execute("SELECT name, count FROM word_sets ORDER BY name_key")
        return [(name, count) for name, count in rows]

    def word_set(self, name: str) -> list[str] | None:
        found = self.db.execute(
            "SELECT words FROM word_sets WHERE name_key = ?", (name.casefold(),)
        ).fetchone()
        return None if found is None else json.loads(found[0])

    def save_word_sets(self, sets: dict[str, list[str]]) -> None:
        """Add sets of words, in place of any with the same names."""
        with self._together():
            self.db.executemany(
                "INSERT OR REPLACE INTO word_sets (name_key, name, count, words)"
                " VALUES (?, ?, ?, ?)",
                [
                    (name.casefold(), name, len(words), compact(words))
                    for name, words in sets.items()
                ],
            )

    def remove_word_set(self, name: str) -> bool:
        """Returns whether it was there."""
        gone = self.db.execute("DELETE FROM word_sets WHERE name_key = ?", (name.casefold(),))
        return gone.rowcount > 0

    def back_up(self, path: Path) -> None:
        """Copy everything into another file, which only appears once it is complete."""
        unfinished: Path = path.with_suffix(".part")
        unfinished.unlink(missing_ok=True)
        copy = sqlite3.connect(unfinished)
        try:
            self.db.backup(copy)
        finally:
            copy.close()
        unfinished.replace(path)


def compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


class DynamoStore:
    """Keeps games in a DynamoDB table keyed on `id`, expiring them through the `expires` field.
    It has nowhere to keep accounts yet, so its games cannot be played for money."""

    keeps_accounts: bool = False

    def __init__(self, table: str, client: Any = None) -> None:
        if client is None:
            import boto3  # Provided by the Lambda runtime; not needed anywhere else

            client = boto3.client("dynamodb")
        self.client: Any = client
        self.table: str = table

    def _item(self, doc: Doc) -> dict[str, Any]:
        return {
            "id": {"S": doc["id"]},
            "version": {"N": str(doc["version"])},
            "expires": {"N": str(doc["expires"])},
            "doc": {"S": json.dumps(doc, separators=(",", ":"))},
        }

    def get(self, game_id: str) -> Doc | None:
        response: dict[str, Any] = self.client.get_item(
            TableName=self.table, Key={"id": {"S": game_id}}, ConsistentRead=True
        )
        item: dict[str, Any] | None = response.get("Item")
        return None if item is None else json.loads(item["doc"]["S"])

    def create(self, doc: Doc) -> None:
        self.client.put_item(
            TableName=self.table,
            Item=self._item(doc),
            ConditionExpression="attribute_not_exists(#id)",
            ExpressionAttributeNames={"#id": "id"},
        )

    def update(self, doc: Doc, expected_version: int, entries: Sequence[Doc] = ()) -> bool:
        if entries:
            raise GameError("This site does not keep accounts")
        try:
            self.client.put_item(
                TableName=self.table,
                Item=self._item(doc),
                ConditionExpression="#version = :expected",
                ExpressionAttributeNames={"#version": "version"},
                ExpressionAttributeValues={":expected": {"N": str(expected_version)}},
            )
        except self.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def log(self, game_id: str, sequence: int, entry: Doc, expires: int) -> None:
        """File one recorded decision as its own small item, beside the game it belongs to."""
        self.client.put_item(
            TableName=self.table,
            Item={
                "id": {"S": f"{game_id}#decision-{sequence:04d}"},
                "expires": {"N": str(expires)},
                "doc": {"S": json.dumps(entry, separators=(",", ":"))},
            },
        )


def default_store() -> Store:
    table: str | None = os.environ.get("GAME_TABLE")
    return DynamoStore(table) if table else SqliteStore(os.environ.get("GAME_FILE") or ":memory:")
