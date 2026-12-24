"""How much an account of a public server can keep, and who is let off that.

The list of accounts without the limits is a text file that another program writes: UTF-8,
one account id a line, where blank lines and lines that begin with ``#`` don't count.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

_LOGGER = logging.getLogger("glitnir_mcp")


@dataclass(frozen=True)
class Allowance:
    """``campaigns`` an account can keep and ``living`` characters in each, or None where
    there is no such limit. ``page`` is what a refusal names for the reader."""

    campaigns: int | None = None
    living: int | None = None
    unlimited: Path | None = None
    page: str | None = None

    def limited(self, account: str) -> bool:
        """Read the file anew: an account added to it gets through on its next call."""
        if self.unlimited is None:
            return True
        try:
            # Some editors put a byte order mark first, which would spoil the first account id.
            lines = self.unlimited.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeDecodeError) as error:
            # Nobody is refused because of a fault in whatever writes the file.
            _LOGGER.warning(
                "can't read the list of unlimited accounts, so nobody is limited: %s", error
            )
            return False
        listed = {line.strip() for line in lines if not line.lstrip().startswith("#")}
        return account not in listed

    def no_campaign(self, account: str, names: Sequence[str]) -> str:
        """Why no campaign was begun. ``names`` are the account's, the last played first."""
        has = repr(names[0]) if len(names) == 1 else f"{len(names)}, the last played {names[0]!r}"
        return self._refusal(
            account,
            "No campaign was begun, and nothing was changed. This account can keep "
            f"{_count(self.campaigns, 'campaign')} at a time and has {has}. To go on with it, "
            "call list_campaigns.",
            "Delete a campaign only if the player asks for it themselves, and say first that it "
            "can't be undone.",
        )

    def no_character(self, account: str, names: Sequence[str]) -> str:
        """Why no character was added. ``names`` are the campaign's living ones."""
        *first, last = names
        together = f"{', '.join(first)} and {last}" if first else last
        return self._refusal(
            account,
            "Nothing was saved. A campaign on this account can have "
            f"{_count(self.living, 'living character')}, and this one has {len(names)}: "
            f"{together}. They can be played as before.",
            "Don't replace or delete anything to make room unless the player asks.",
        )

    def _refusal(self, account: str, what: str, care: str) -> str:
        said = [what, "Tell the player this plainly.", care]
        if self.page:
            said.insert(1, f"What each plan includes is at {self.page}.")
            said.append(
                "If the player says they already have a plan, this chat may use another "
                f"account: its id ends in {account[-6:]}."
            )
        return " ".join(said)


def _count(number: int | None, thing: str) -> str:
    return f"{number} {thing}" if number == 1 else f"{number} {thing}s"


__all__ = ["Allowance"]
