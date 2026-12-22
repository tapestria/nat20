"""The one error a tool raises on purpose."""

from __future__ import annotations


class GameError(Exception):
    """A request the rules or the campaign refuse. Its message is written for
    the assistant: what is wrong and what to do instead. Nothing was changed."""


__all__ = ["GameError"]
