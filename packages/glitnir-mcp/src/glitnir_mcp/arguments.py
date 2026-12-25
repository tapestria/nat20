"""What a call's arguments get wrong, in words the assistant can act on.

The SDK leaves an argument that a tool doesn't have out without a word, so a misspelled
`preview` would cast the spell. Its other refusals quote the validator."""

from __future__ import annotations

import difflib
import re
from collections.abc import Collection, Mapping
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, InputRequiredResult
from pydantic import BaseModel, BeforeValidator, ValidationError

_MOST = 5
_SHOULD = re.compile(r"^\w+ should ")


def only_known(model: type[BaseModel]) -> BeforeValidator:
    """Refuse a part that ``model`` hasn't. The model itself lets it pass: a campaign saved by
    a later version must still open."""

    def check(given: Any) -> Any:
        if isinstance(given, dict) and (unknown := [*(given.keys() - model.model_fields.keys())]):
            raise ValueError(_unknown("It", sorted(map(str, unknown)), model.model_fields))
        return given

    return BeforeValidator(check)


class CheckedServer(MCPServer[Any]):
    """A server that says which arguments of a call are wrong, and what they can be."""

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        # Its own tools alone: those of a server beside it may be slow to list, and that server
        # checks their arguments.
        tool = next((tool for tool in await super().list_tools() if tool.name == name), None)
        known = arguments if tool is None else tool.input_schema.get("properties", {})
        if unknown := [each for each in arguments if each not in known]:
            raise ToolError(f"{_unknown(name, unknown, known)} Nothing was done.")
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as exc:
            if not isinstance(exc.__cause__, ValidationError):
                raise
            raise ToolError(f"{_wrong(exc.__cause__, arguments)}\nNothing was done.") from None


def _unknown(tool: str, unknown: Collection[str], known: Collection[str]) -> str:
    names = ", ".join(f"`{name[:40]}`" for name in [*unknown][:_MOST])
    near = [difflib.get_close_matches(name.lower(), known, n=1, cutoff=0.7) for name in unknown]
    if all(near):
        hint = f"Did you mean {', '.join(f'`{name}`' for [name] in near)}?"
    else:
        hint = f"It takes {', '.join(known) or 'none'}."
    return f"{tool} has no argument {names}. {hint}"


def _wrong(exc: ValidationError, arguments: Mapping[str, Any]) -> str:
    problems = dict.fromkeys(_problem(error, arguments) for error in exc.errors(include_url=False))
    lines = [*problems][:_MOST]
    if more := len(problems) - len(lines):
        lines.append(f"{more} more like these.")
    return "\n".join(lines)


def _problem(error: Mapping[str, Any], arguments: Mapping[str, Any]) -> str:
    said = error["msg"].removeprefix("Value error, ")
    where = _where(error["loc"], arguments)
    if error["type"] == "missing":
        return f"`{where}` is missing."
    if _SHOULD.match(said):
        return f"`{where}` must {_SHOULD.sub('', said)}."
    return f"`{where}`: {said}"


def _where(steps: tuple[int | str, ...], arguments: Any) -> str:
    """The argument and the place in it. The validator's own marks for the form it tried stand
    between them: whatever isn't in the arguments is one, but for the name of a missing part."""
    first, *rest = steps
    place, here = str(first), arguments.get(first)
    for number, step in enumerate(rest):
        if isinstance(here, dict) and (step in here or number == len(rest) - 1):
            if step not in here and not str(step).isidentifier():
                continue
            place, here = f"{place}.{step}", here.get(step)
        elif isinstance(here, list) and isinstance(step, int) and step < len(here):
            place, here = f"{place}[{step}]", here[step]
    return place


__all__ = ["CheckedServer", "only_known"]
