"""Inviting people to a game by their account."""

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

os.environ["TRACKER_TOKEN"] = "test-token"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tracker"))

import handler as tracker  # noqa: E402
import rooms  # noqa: E402
from store import DynamoStore, SqliteStore  # noqa: E402

LOOK: dict[str, str] = {"hair": "bob"}


@pytest.fixture(autouse=True)
def store(monkeypatch: pytest.MonkeyPatch) -> SqliteStore:
    fresh = SqliteStore()
    monkeypatch.setattr(tracker, "STORE", fresh)
    monkeypatch.setattr(rooms, "AGENT_TURN_SECONDS", 0)
    return fresh


@pytest.fixture
def ann() -> str:
    return new("Ann")


@pytest.fixture
def ben() -> str:
    return new("Ben")


def call(body: object, api: str = "game") -> tuple[int, dict[str, Any]]:
    event = {
        "requestContext": {"http": {"method": "POST"}},
        "rawPath": f"/test-token/api/{api}",
        "body": json.dumps(body),
    }
    response = tracker.handler(event)
    return response["statusCode"], json.loads(response["body"])


def ok(body: object, api: str = "game") -> dict[str, Any]:
    status, response = call(body, api)
    assert status == 200, response
    return response


def refused(body: object, api: str = "game") -> str:
    status, response = call(body, api)
    assert status == 400, response
    return response["error"]


def new(name: str) -> str:
    return ok({"op": "create", "name": name, "look": LOOK}, "account")["person"]["id"]


def room(host: str | None = None, kind: str = "whist", **settings: Any) -> dict[str, Any]:
    create = {"op": "create", "kind": kind, "name": "Ann", "bots": 0, "me": host, "account": host}
    return ok(create | settings)


def member(made: dict[str, Any], op: str, **more: Any) -> dict[str, Any]:
    return {"op": op, "game": made["game"], "key": made["key"]} | more


def invited(who: str) -> list[dict[str, Any]]:
    return ok({"op": "list", "me": who}, "invites")["invites"]


def join(invite: dict[str, Any], who: str | None, **more: Any) -> dict[str, Any]:
    account = who if invite["money"] else None
    taking = {"op": "join", "game": invite["game"], "code": invite["join"], "name": "Ben"}
    return taking | {"me": who, "account": account} | more


@pytest.mark.parametrize("money", [False, True])
@pytest.mark.parametrize("kind", ["stopbus", "trumps", "sevens", "blob", "whist", "codenames"])
def test_an_invitation_is_all_someone_needs_to_join(
    ann: str, ben: str, kind: str, money: bool
) -> None:
    if kind == "codenames" and money:
        return  # It can't be played for money
    made = room(ann, kind, invite=[ben], money=money)
    assert made["invites"] == {ann: "here", ben: "invited"}
    [invite] = invited(ben)
    assert invite == {
        "game": made["game"],
        "kind": kind,
        "join": made["view"]["join"],
        "by": "Ann",
        "money": money,
    }
    assert invited(ann) == []

    joined = ok(join(invite, ben))
    assert joined["view"]["people"] == ["Ann", "Ben"]
    assert joined["invites"] == {ann: "here", ben: "here"}
    assert invited(ben) == []


def test_anyone_in_the_waiting_room_can_invite_someone(ann: str, ben: str) -> None:
    cat = new("Cat")
    made = room(ann, "sevens")
    assert invited(ben) == []
    assert ok(member(made, "invite", who=ben))["invites"][ben] == "invited"
    [invite] = invited(ben)
    theirs = ok(join(invite, ben))
    ok(member(theirs, "invite", who=cat))
    assert [invite["by"] for invite in invited(cat)] == ["Ben"]


def test_the_host_sees_that_someone_declined_and_can_ask_again(ann: str, ben: str) -> None:
    made = room(ann, invite=[ben])
    version = made["view"]["version"]
    decline = {"op": "decline", "me": ben, "game": made["game"]}
    assert ok(decline, "invites") == {"invites": []}
    # The waiting room asks what has changed since the version it knows
    assert ok(member(made, "state", version=version))["invites"] == {ann: "here", ben: "declined"}
    assert ok(decline, "invites") == {"invites": []}

    assert ok(member(made, "invite", who=ben))["invites"][ben] == "invited"
    assert len(invited(ben)) == 1


def test_invitations_go_once_the_game_cannot_be_joined(ann: str, ben: str) -> None:
    cat = new("Cat")
    started, ended = (room(ann, "sevens", invite=[ben], bots=2) for _ in range(2))
    full = room(ann, "whist", invite=[ben, cat])
    assert [invite["kind"] for invite in invited(ben)] == ["whist", "sevens", "sevens"]
    ok(member(started, "start"))
    ok(member(ended, "end"))
    [last] = invited(ben)
    assert last["game"] == full["game"]

    ok(join(invited(cat)[0], cat, name="Cat"))
    assert invited(ben) == []
    assert "full" in refused(join(last, ben))
    assert "already started" in refused(member(started, "invite", who=ben))
    assert "full" in refused(member(full, "invite", who=ben))


def test_an_invitation_to_an_old_game_goes(store: SqliteStore, ann: str, ben: str) -> None:
    made = room(ann, invite=[ben])
    doc = store.get(made["game"])
    assert doc is not None
    version = doc["version"]
    store.update(doc | {"version": version + 1, "expires": int(time.time()) - 5}, version)
    assert invited(ben) == []


def test_someone_who_joins_through_the_link_is_no_longer_invited(ann: str, ben: str) -> None:
    made = room(ann, "sevens", invite=[ben])
    link = {"game": made["game"], "join": made["view"]["join"], "money": False}
    assert ok(join(link, ben))["invites"][ben] == "here"
    assert "Ben is already in this game" in refused(member(made, "invite", who=ben))
    # A phone nobody is logged in to, or that makes up an account, still gets a place
    assert ok(join(link, None, name="Dan"))["view"]["people"] == ["Ann", "Ben", "Dan"]
    assert len(ok(join(link, "made-up", name="Eve"))["invites"]) == 2


def test_a_host_who_is_not_logged_in_can_invite(ben: str) -> None:
    room(None, invite=[ben])
    assert [invite["by"] for invite in invited(ben)] == ["Ann"]


def test_a_waiting_room_from_before_there_were_invitations(
    store: SqliteStore, ann: str, ben: str
) -> None:
    made = room(ann, "sevens")
    doc = store.get(made["game"])
    assert doc is not None
    doc.pop("invites", None)
    del doc["people"][0]["who"]
    assert store.update(doc | {"version": doc["version"] + 1}, doc["version"])
    assert invited(ben) == []
    assert ok(member(made, "state"))["invites"] == {}
    assert ok(member(made, "invite", who=ben))["invites"] == {ben: "invited"}
    ok(join(invited(ben)[0], ben))


def test_invitations_that_make_no_sense_change_nothing(
    store: SqliteStore, ann: str, ben: str
) -> None:
    made = room(ann)
    before = store.get(made["game"])
    for who in ("nobody", None, 3, [ben], ann):
        refused(member(made, "invite", who=who))
        refused({"op": "create", "kind": "whist", "bots": 0, "me": ann, "invite": [who]})
    refused({"op": "create", "kind": "whist", "bots": 0, "invite": ben})
    assert "full" in refused({"op": "create", "kind": "whist", "bots": 1, "invite": [ben]})
    assert "not for this game" in refused(member(made, "invite", who=ben) | {"key": "wrong"})

    for body in ([], {"op": "list"}, {"op": "list", "me": "nobody"}, {"op": "?", "me": ann}):
        refused(body, "invites")
    for game in (made["game"], "nothing", None, 4):
        ok({"op": "decline", "me": ben, "game": game}, "invites")
    assert store.get(made["game"]) == before
    assert invited(ben) == []


def test_a_site_without_accounts_has_no_invitations(
    monkeypatch: pytest.MonkeyPatch, ann: str, ben: str
) -> None:
    class Hosted(SqliteStore):
        keeps_accounts = False

    monkeypatch.setattr(tracker, "STORE", Hosted())
    made = room(None, "sevens")
    assert "invites" not in made
    assert "does not keep accounts" in refused(member(made, "invite", who=ben))
    assert "does not keep accounts" in refused({"op": "list", "me": ben}, "invites")
    monkeypatch.setattr(tracker, "STORE", DynamoStore("games", client=object()))
    assert "does not keep accounts" in refused({"op": "list", "me": ben}, "invites")
