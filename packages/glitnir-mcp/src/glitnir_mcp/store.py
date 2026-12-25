"""Campaigns in SQLite, one row each, and what each account made up, one row a thing.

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
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from glitnir_mcp import items, monsters
from glitnir_mcp.campaign import Campaign
from glitnir_mcp.errors import GameError
from glitnir_mcp.homebrew import MOST, Library, take_in
from glitnir_mcp.items import CustomItem
from glitnir_mcp.monsters import CustomMonster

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
# An account's library begins with the homebrew of its campaigns. Of two with one name it
# gets the one played last, and of more than a hundred the newest. Each campaign keeps its own.
_ADD_LIBRARIES = (
    """
    CREATE TABLE homebrew (
        owner TEXT NOT NULL,
        kind TEXT NOT NULL,
        slug TEXT NOT NULL,
        state TEXT NOT NULL,
        PRIMARY KEY (owner, kind, slug)
    )
    """,
    """
    INSERT INTO homebrew (owner, kind, slug, state)
    SELECT owner, kind, slug, state FROM (
        SELECT *, row_number() OVER (PARTITION BY owner, kind ORDER BY age) AS place FROM (
            SELECT *, row_number() OVER (PARTITION BY owner, kind, slug ORDER BY age) AS version
            FROM (
                SELECT owner, kinds.value AS kind, json_extract(made.value, '$.slug') AS slug,
                    made.value AS state,
                    row_number() OVER (
                        ORDER BY updated_at DESC, campaigns.rowid DESC, made.key DESC
                    ) AS age
                FROM campaigns, json_each('["items", "monsters"]') AS kinds,
                    json_each(campaigns.state, '$.' || kinds.value) AS made
                WHERE owner IS NOT NULL
            )
        )
        WHERE version = 1
    )
    WHERE place <= 100 ORDER BY place DESC
    """,
    "PRAGMA user_version = 2",
)
# No 0/o, 1/l/i: people read these codes aloud and retype them.
_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
_CODE_LENGTH = 16
MOST_CAMPAIGNS = 50

# What an account has of a thing that a call made or removed: the same as the campaign,
# another one with its name, or none.
OnAccount = Literal["same", "other", "none"]


@dataclass
class Saved:
    """What a save did beside the campaign."""

    # The names of the homebrew it copied into the campaign from the account.
    brought: list[str]
    on_account: OnAccount


@dataclass
class Row:
    """A loaded campaign and the version it was read at."""

    key: str
    version: int
    campaign: Campaign
    owner: str | None
    # Empty on a server without accounts.
    library: Library


@dataclass
class Listed:
    """A campaign as its owner's list shows it."""

    name: str
    code: str
    heroes: list[str]
    fighting: bool
    # The last save, in UTC.
    played: str


class FullError(Exception):
    """The account keeps as many campaigns as it may."""

    def __init__(self, names: list[str]) -> None:
        super().__init__()
        self.names = names  # the last played first


class ChangedMeanwhileError(GameError):
    """Another call saved the campaign after this one read it. Nothing was saved."""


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
            _write_ahead(db)
            # Two servers may start on one file at once, and only one may bring it up to date.
            db.execute("BEGIN IMMEDIATE")
            db.execute(_SCHEMA)
            version = db.execute("PRAGMA user_version").fetchone()[0]
            for number, statements in enumerate((_ADD_ACCOUNTS, _ADD_LIBRARIES), start=1):
                if version < number:
                    for statement in statements:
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

    def create(
        self, campaign: Campaign, owner: str | None = None, *, most: int | None = None
    ) -> str:
        """Save a new campaign and return its code. ``FullError`` when the owner has ``most``."""
        code = _new_code()
        shown = None if owner is None else code
        with self._connect() as db:
            # Two calls at once can't both take the last place or the same name.
            db.execute("BEGIN IMMEDIATE")
            if owner is not None:
                _check_room(db, campaign.name, owner, most)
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
        campaign = Campaign.model_validate_json(row["state"])
        return Row(
            key=row["key"],
            version=row["version"],
            campaign=campaign,
            owner=row["owner"],
            library=Library(
                items=[
                    CustomItem.model_validate_json(state)
                    for state in self._homebrew(row["owner"], "items", but=campaign.items)
                ],
                monsters=[
                    CustomMonster.model_validate_json(state)
                    for state in self._homebrew(row["owner"], "monsters", but=campaign.monsters)
                ],
            ),
        )

    def _homebrew(
        self, owner: str | None, kind: str, *, but: Sequence[CustomItem | CustomMonster] = ()
    ) -> list[str]:
        """An account's things of one kind, but those with the same names."""
        with self._connect() as db:
            made = db.execute(
                "SELECT slug, state FROM homebrew WHERE owner = ? AND kind = ? ORDER BY rowid",
                (owner, kind),
            ).fetchall()
        here = {one.slug for one in but}
        return [row["state"] for row in made if row["slug"] not in here]

    def listed(self, owner: str) -> list[Listed]:
        """An account's campaigns, the last played first."""
        return [_listed(row) for row in self._owned(owner)]

    def export(self, code: str) -> str:
        """Everything kept about a campaign without an owner, as JSON."""
        return _as_json(_kept(self._find(code, None)))

    def export_account(self, owner: str) -> str:
        """Everything kept about an account, as JSON."""
        return _as_json(
            {
                "account": owner,
                "campaigns": [_kept(row) for row in self._owned(owner)],
                "homebrew": {
                    kind: [json.loads(state) for state in self._homebrew(owner, kind)]
                    for kind in ("items", "monsters")
                },
            }
        )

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
        self._erase(row["key"], "DELETE FROM campaigns WHERE key = ?")
        return real_name

    def delete_account(self, owner: str) -> tuple[int, int]:
        """Remove everything of an account for good. Returns how many campaigns there were
        and how many homebrew items and monsters."""
        campaigns, homebrew = self._erase(
            owner,
            "DELETE FROM campaigns WHERE owner = ?",
            "DELETE FROM homebrew WHERE owner = ?",
        )
        return campaigns, homebrew

    def _erase(self, value: str, *statements: str) -> list[int]:
        with self._connect() as db:
            erased = [db.execute(statement, (value,)).rowcount for statement in statements]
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

    def save(
        self,
        row: Row,
        *,
        made: CustomItem | CustomMonster | None = None,
        before: CustomItem | CustomMonster | None = None,
        removed: CustomItem | CustomMonster | None = None,
    ) -> Saved:
        """Save the campaign, and what the call ``made`` or ``removed`` in the library of its
        account: both or neither. ``before`` is what the campaign had in place of ``made``."""
        saved = Saved(take_in(row.campaign, row.library), "none")
        with self._connect() as db:
            written = db.execute(
                "UPDATE campaigns SET version = version + 1, state = ?, "
                "updated_at = CURRENT_TIMESTAMP WHERE key = ? AND version = ?",
                (row.campaign.model_dump_json(), row.key, row.version),
            ).rowcount
            if not written:
                raise ChangedMeanwhileError(
                    "Another call changed this campaign first, so this one did nothing. "
                    "Call get_campaign to see where things stand, then try again."
                )
            if row.owner is not None and made is not None:
                saved.on_account = _shelve(db, row.owner, made, before)
            if row.owner is not None and removed is not None:
                saved.on_account = _unshelve(db, row.owner, removed)
        return saved


def _write_ahead(db: sqlite3.Connection) -> None:
    """Turn on SQLite's write-ahead log. For this alone it doesn't wait for another writer,
    whatever the timeout."""
    until = time.monotonic() + 10
    while True:
        try:
            db.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY or time.monotonic() > until:
                raise
            time.sleep(0.05)
        else:
            return


def _kind(made: CustomItem | CustomMonster) -> str:
    return "items" if isinstance(made, CustomItem) else "monsters"


def _shelved(
    db: sqlite3.Connection, owner: str, like: CustomItem | CustomMonster
) -> CustomItem | CustomMonster | None:
    """What the account has under the name of ``like``."""
    row = db.execute(
        "SELECT state FROM homebrew WHERE owner = ? AND kind = ? AND slug = ?",
        (owner, _kind(like), like.slug),
    ).fetchone()
    return None if row is None else type(like).model_validate_json(row["state"])


def _unshelve(db: sqlite3.Connection, owner: str, removed: CustomItem | CustomMonster) -> OnAccount:
    """Take a thing out of the account's library. Another one with its name may be the only
    copy there is, so that stays."""
    theirs = _shelved(db, owner, removed)
    if theirs is None:
        return "none"
    if theirs != removed:
        return "other"
    db.execute(
        "DELETE FROM homebrew WHERE owner = ? AND kind = ? AND slug = ?",
        (owner, _kind(removed), removed.slug),
    )
    return "same"


def _shelve(
    db: sqlite3.Connection,
    owner: str,
    made: CustomItem | CustomMonster,
    before: CustomItem | CustomMonster | None,
) -> OnAccount:
    """Put a thing in the account's library, in place of the one it corrects."""
    kind, state = _kind(made), made.model_dump_json()
    theirs = _shelved(db, owner, made)
    if theirs is not None:
        if theirs not in (before, made) and not _lost(theirs):
            return "other"
        db.execute(
            "UPDATE homebrew SET state = ? WHERE owner = ? AND kind = ? AND slug = ?",
            (state, owner, kind, made.slug),
        )
        return "same"
    there = db.execute(
        "SELECT count(*) FROM homebrew WHERE owner = ? AND kind = ?", (owner, kind)
    ).fetchone()[0]
    if there >= MOST:
        if before is not None:
            return "none"
        raise GameError(
            f"Nothing was made. This account has {there} homebrew {kind}, and the most is {MOST}. "
            f"Ask the player which one to give up: find_{kind} with source homebrew lists them, "
            "and remove_creation removes one."
        )
    db.execute(
        "INSERT INTO homebrew (owner, kind, slug, state) VALUES (?, ?, ?, ?)",
        (owner, kind, made.slug, state),
    )
    return "same"


def _lost(made: CustomItem | CustomMonster) -> bool:
    lost = items.lost(made) if isinstance(made, CustomItem) else monsters.lost(made)
    return lost is not None


def _check_room(db: sqlite3.Connection, name: str, owner: str, most: int | None) -> None:
    """Refuse a campaign too many, or a second one with the same name: the name is what a
    player confirms before one is deleted."""
    saved = db.execute(
        "SELECT json_extract(state, '$.name') AS name, code FROM campaigns WHERE owner = ? "
        "ORDER BY updated_at DESC, rowid DESC",
        (owner,),
    ).fetchall()
    for row in saved:
        if row["name"].casefold() == name.casefold():
            raise GameError(
                f"This account already has a campaign called {row['name']!r}, with the code "
                f"{row['code']}. Continue it with get_campaign, or ask the player for another name."
            )
    if most is not None and len(saved) >= most:
        raise FullError([row["name"] for row in saved])
    if len(saved) >= MOST_CAMPAIGNS:
        raise GameError(
            f"This account has {MOST_CAMPAIGNS} campaigns, the most it can keep. Ask the player "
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


__all__ = [
    "MOST_CAMPAIGNS",
    "ChangedMeanwhileError",
    "FullError",
    "Listed",
    "OnAccount",
    "Row",
    "Saved",
    "Store",
    "code_key",
]
