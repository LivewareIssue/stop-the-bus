"""Inviting people to a game from its waiting room, by the account they play with.

An invitation is kept in the game's own document. `invites` has one for each account that has been
asked: who it is `by`, and whether they `declined`. It is taken out once they join. Nothing has to
be tidied up when the game starts, fills up or is ended, because people are only shown invitations
to games they could still join.
"""

from typing import Any

import accounts
from rooms import Doc, GameError, is_full


def send(doc: Doc, person: int, who: object, max_players: int, store: Any) -> None:
    """Ask somebody to join. Asking again after they declined is fine."""
    if not store.keeps_accounts:
        raise GameError("This site does not keep accounts")
    if doc["phase"] != "lobby":
        raise GameError("That game has already started")
    if is_full(doc, max_players):
        raise GameError("That game is full")
    account: Doc = accounts.person_in(store, who)
    if any(info.get("who") == account["id"] for info in doc["people"]):
        raise GameError(f"{account['name']} is already in this game")
    invitation: Doc = {"by": doc["people"][person]["name"], "declined": False}
    doc.setdefault("invites", {})[account["id"]] = invitation


def shown(doc: Doc) -> Doc:
    """Who has been invited, as part of an answer to someone in the waiting room. By account, it
    says whether they are `here`, `invited` or `declined`."""
    if doc["phase"] != "lobby":
        return {}
    asked: dict[str, str] = {
        who: "declined" if invitation["declined"] else "invited"
        for who, invitation in doc.get("invites", {}).items()
    }
    here: dict[str, str] = {info["who"]: "here" for info in doc["people"] if info.get("who")}
    return {"invites": asked | here}


def describe(doc: Doc, who: str) -> Doc:
    """An invitation as the person it is for sees it, with what they need to join."""
    about: Doc = {"game": doc["id"], "kind": doc["kind"], "join": doc["join"]}
    return about | {"by": doc["invites"][who]["by"], "money": bool(doc.get("money"))}
