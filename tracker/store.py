"""Where online games are kept between requests.

A game is one JSON document with a version number. Saving only succeeds if the stored version is
the one the request started from, so two people acting at the same moment cannot overwrite each
other: the slower request is told to look again.
"""

import json
import os
from typing import Any, Protocol

type Doc = dict[str, Any]


class Store(Protocol):
    def get(self, game_id: str) -> Doc | None: ...

    def create(self, doc: Doc) -> None: ...

    def update(self, doc: Doc, expected_version: int) -> bool: ...

    def log(self, game_id: str, sequence: int, entry: Doc, expires: int) -> None: ...


class MemoryStore:
    """Keeps games in this process. For tests and for running on your own machine."""

    def __init__(self) -> None:
        self.items: dict[str, str] = {}
        self.records: dict[str, list[Doc]] = {}

    def get(self, game_id: str) -> Doc | None:
        saved: str | None = self.items.get(game_id)
        return None if saved is None else json.loads(saved)

    def create(self, doc: Doc) -> None:
        self.items[doc["id"]] = json.dumps(doc)

    def update(self, doc: Doc, expected_version: int) -> bool:
        current: Doc | None = self.get(doc["id"])
        if current is None or current["version"] != expected_version:
            return False
        self.items[doc["id"]] = json.dumps(doc)
        return True

    def log(self, game_id: str, sequence: int, entry: Doc, expires: int) -> None:
        self.records.setdefault(game_id, []).append(entry)


class DynamoStore:
    """Keeps games in a DynamoDB table keyed on `id`, expiring them through the `expires` field."""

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

    def update(self, doc: Doc, expected_version: int) -> bool:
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
    return DynamoStore(table) if table else MemoryStore()
