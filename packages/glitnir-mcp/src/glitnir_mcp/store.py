"""Campaigns in SQLite, one row each.

A campaign code is the only key to a campaign, so the file holds its hash and
never the code. Each row has a version number, and a save names the version it
read: of two calls that read the same version, the slower one is refused.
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
# No 0/o, 1/l/i: people read these codes aloud and retype them.
_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
_CODE_LENGTH = 16


@dataclass
class Row:
    """A loaded campaign and the version it was read at."""

    key: str
    version: int
    campaign: Campaign


def code_key(code: str) -> str:
    """The stored form of a campaign code, however it was typed."""
    return hashlib.sha256(_plain(code).encode()).hexdigest()


def _plain(code: str) -> str:
    return re.sub(r"[^a-z0-9]", "", code.lower())


class Store:
    def __init__(self, path: Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(_SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self._path, timeout=10)
        # Every write zeroes what it replaces. Otherwise a deleted campaign's text, or
        # an older version of it, stays readable in the file.
        db.execute("PRAGMA secure_delete = ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, campaign: Campaign) -> str:
        """Save a new campaign and return its code."""
        letters = "".join(secrets.choice(_ALPHABET) for _ in range(_CODE_LENGTH))
        code = "-".join(letters[i : i + 4] for i in range(0, _CODE_LENGTH, 4))
        with self._connect() as db:
            db.execute(
                "INSERT INTO campaigns (key, version, state) VALUES (?, 1, ?)",
                (code_key(code), campaign.model_dump_json()),
            )
        return code

    def load(self, code: str) -> Row:
        key, version, state, _, _ = self._find(code)
        return Row(key=key, version=version, campaign=Campaign.model_validate_json(state))

    def export(self, code: str) -> str:
        """Everything kept about a campaign, as JSON."""
        key, _, state, created_at, updated_at = self._find(code)
        kept = {
            "code_sha256": key,
            "created_at": created_at,
            "updated_at": updated_at,
            "campaign": json.loads(state),
        }
        return json.dumps(kept, indent=2, ensure_ascii=False)

    def delete(self, code: str) -> str:
        """Remove a campaign from the file for good and return its name."""
        key, _, state, _, _ = self._find(code)
        with self._connect() as db:
            db.execute("DELETE FROM campaigns WHERE key = ?", (key,))
        with self._connect() as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return str(json.loads(state)["name"])

    def _find(self, code: str) -> tuple[str, int, str, str, str]:
        key = code_key(code)
        length = len(_plain(code))
        if length != _CODE_LENGTH:
            raise GameError(
                f"This code has {length} letters and digits, and a campaign code has "
                f"{_CODE_LENGTH}, in four groups of four. Copy it again exactly as the player "
                "wrote it, from its first character to its last."
            )
        with self._connect() as db:
            row = db.execute(
                "SELECT key, version, state, created_at, updated_at FROM campaigns WHERE key = ?",
                (key,),
            ).fetchone()
        if row is None:
            raise GameError(
                "No campaign has this code. Check it with the player, "
                "or begin a new campaign with start_campaign."
            )
        found: tuple[str, int, str, str, str] = row
        return found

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


__all__ = ["Row", "Store", "code_key"]
