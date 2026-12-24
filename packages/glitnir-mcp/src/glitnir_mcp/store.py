"""Campaigns in SQLite, one row each.

On a server without accounts a campaign's code is the only key to it, so the file holds
the code's hash and never the code. With accounts a campaign opens only for its owner, and
the code is kept to show it in their list.

Each row has a version number, and a save names the version it read: of two calls that
read the same version, the slower one is refused.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from glitnir_mcp.campaign import Campaign
from glitnir_mcp.errors import GameError

_SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns (
    key TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""
# Only additions, so an earlier version of the server still opens the file. But what it
# doesn't know in a campaign, such as homebrew monsters, is gone once it saves that
# campaign: whoever goes back needs the copy made before the update.
_ADD_ACCOUNTS = (
    "ALTER TABLE campaigns ADD COLUMN owner TEXT",
    "ALTER TABLE campaigns ADD COLUMN code TEXT",
    "CREATE INDEX campaigns_by_owner ON campaigns (owner)",
    "PRAGMA user_version = 1",
)
# No 0/o, 1/l/i: people read these codes aloud and retype them.
_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
_CODE_LENGTH = 16
_MOST_CAMPAIGNS = 50


@dataclass
class Row:
    """A loaded campaign and the version it was read at."""

    key: str
    version: int
    campaign: Campaign


@dataclass
class Listed:
    """A campaign as its owner's list shows it."""

    name: str
    code: str
    heroes: list[str]
    fighting: bool
    # The last save, in UTC.
    played: str


def code_key(code: str) -> str:
    """The stored form of a campaign code, however it was typed."""
    return hashlib.sha256(_plain(code).encode()).hexdigest()


def _plain(code: str) -> str:
    return re.sub(r"[^a-z0-9]", "", code.lower())


def _new_code() -> str:
    letters = "".join(secrets.choice(_ALPHABET) for _ in range(_CODE_LENGTH))
    return "-".join(letters[i : i + 4] for i in range(0, _CODE_LENGTH, 4))


class Store:
    """``owner`` is the account that calls, or None on a server without accounts."""

    def __init__(self, path: Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            # Two servers may start on one file at once, and only one may add the columns.
            db.execute("BEGIN IMMEDIATE")
            db.execute(_SCHEMA)
            if db.execute("PRAGMA user_version").fetchone()[0] < 1:
                for statement in _ADD_ACCOUNTS:
                    db.execute(statement)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self._path, timeout=10)
        db.row_factory = sqlite3.Row
        # Every write zeroes what it replaces. Otherwise a deleted campaign's text, or
        # an older version of it, stays readable in the file.
        db.execute("PRAGMA secure_delete = ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, campaign: Campaign, owner: str | None = None) -> str:
        """Save a new campaign and return its code."""
        code = _new_code()
        shown = None if owner is None else code
        with self._connect() as db:
            # Two calls at once can't both take the last place or the same name.
            db.execute("BEGIN IMMEDIATE")
            if owner is not None:
                _check_room(db, campaign.name, owner)
            db.execute(
                "INSERT INTO campaigns (key, version, state, owner, code) VALUES (?, 1, ?, ?, ?)",
                (
                    code_key(code),
                    campaign.model_dump_json(),
                    owner,
                    shown,
                ),
            )
        return code

    def load(self, code: str, owner: str | None = None) -> Row:
        row = self._find(code, owner)
        return Row(
            key=row["key"],
            version=row["version"],
            campaign=Campaign.model_validate_json(row["state"]),
        )

    def listed(self, owner: str) -> list[Listed]:
        """An account's campaigns, the last played first."""
        return [_listed(row) for row in self._owned(owner)]

    def export(self, code: str) -> str:
        """Everything kept about a campaign without an owner, as JSON."""
        return _as_json(_kept(self._find(code, None)))

    def export_account(self, owner: str) -> str:
        """Everything kept about an account, as JSON."""
        return _as_json({"account": owner, "campaigns": [_kept(r) for r in self._owned(owner)]})

    def delete(self, code: str, owner: str | None = None, *, name: str | None = None) -> str:
        """Remove a campaign from the file for good and return its name. A ``name`` that
        isn't the campaign's stops it."""
        row = self._find(code, owner)
        real_name = str(json.loads(row["state"])["name"])
        if name is not None and name != real_name:
            raise GameError(
                f"The campaign with this code is called {real_name!r}, not {name[:80]!r}, so "
                "nothing was deleted. Ask the player which campaign they mean."
            )
        self._erase("DELETE FROM campaigns WHERE key = ?", row["key"])
        return real_name

    def delete_account(self, owner: str) -> int:
        """Remove all of an account's campaigns for good and return how many there were."""
        return self._erase("DELETE FROM campaigns WHERE owner = ?", owner)

    def _erase(self, statement: str, value: str) -> int:
        with self._connect() as db:
            erased = db.execute(statement, (value,)).rowcount
        with self._connect() as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return erased

    def _find(self, code: str, owner: str | None) -> sqlite3.Row:
        """The row with this code. An account opens its own campaigns alone, and a server
        without accounts only those that have no owner."""
        with self._connect() as db:
            row: sqlite3.Row | None = db.execute(
                "SELECT * FROM campaigns WHERE key = ?", (code_key(code),)
            ).fetchone()
        if row is not None and row["owner"] == owner:
            return row
        if owner is not None:
            # The same words whether or not somebody else's campaign has this code.
            raise GameError("No campaign on this account has this code. Call list_campaigns.")
        if row is not None:
            raise GameError("This campaign belongs to an account, so its code doesn't open it.")
        raise GameError(_wrong_code(code))

    def _owned(self, owner: str) -> list[sqlite3.Row]:
        with self._connect() as db:
            return db.execute(
                "SELECT * FROM campaigns WHERE owner = ? ORDER BY updated_at DESC, rowid DESC",
                (owner,),
            ).fetchall()

    def rulings(self) -> list[tuple[str, str]]:
        """Every campaign's rulings, as (SRD entry or "", text)."""
        with self._connect() as db:
            return db.execute(
                "SELECT coalesce(json_extract(note.value, '$.rule'), ''), "
                "json_extract(note.value, '$.text') "
                "FROM campaigns, json_each(campaigns.state, '$.rulings') AS note ORDER BY 1, 2"
            ).fetchall()

    def save(self, row: Row) -> None:
        with self._connect() as db:
            written = db.execute(
                "UPDATE campaigns SET version = version + 1, state = ?, "
                "updated_at = CURRENT_TIMESTAMP WHERE key = ? AND version = ?",
                (row.campaign.model_dump_json(), row.key, row.version),
            ).rowcount
        if not written:
            raise GameError(
                "Another call changed this campaign first, so this one did nothing. "
                "Call get_campaign to see where things stand, then try again."
            )


def _check_room(db: sqlite3.Connection, name: str, owner: str) -> None:
    """Refuse a campaign too many, or a second one with the same name: the name is what a
    player confirms before one is deleted."""
    saved = db.execute(
        "SELECT json_extract(state, '$.name') AS name, code FROM campaigns WHERE owner = ?",
        (owner,),
    ).fetchall()
    for row in saved:
        if row["name"].casefold() == name.casefold():
            raise GameError(
                f"This account already has a campaign called {row['name']!r}, with the code "
                f"{row['code']}. Continue it with get_campaign, or ask the player for another name."
            )
    if len(saved) >= _MOST_CAMPAIGNS:
        raise GameError(
            f"This account has {_MOST_CAMPAIGNS} campaigns, the most it can keep. Ask the player "
            "which one to delete, then call delete_campaign."
        )


def _wrong_code(code: str) -> str:
    length = len(_plain(code))
    if length != _CODE_LENGTH:
        return (
            f"This code has {length} letters and digits, and a campaign code has "
            f"{_CODE_LENGTH}, in four groups of four. Copy it again exactly as the player "
            "wrote it, from its first character to its last."
        )
    return (
        "No campaign has this code. Check it with the player, "
        "or begin a new campaign with start_campaign."
    )


def _listed(row: sqlite3.Row) -> Listed:
    state = json.loads(row["state"])
    return Listed(
        name=state["name"],
        code=row["code"],
        heroes=[character["name"] for character in state["characters"]],
        fighting=state["fight"] is not None,
        played=row["updated_at"],
    )


def _kept(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "code_sha256": row["key"],
        "code": row["code"],
        "owner": row["owner"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "campaign": json.loads(row["state"]),
    }


def _as_json(kept: dict[str, Any]) -> str:
    return json.dumps(kept, indent=2, ensure_ascii=False)


__all__ = ["Listed", "Row", "Store", "code_key"]
