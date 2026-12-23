"""``glitnir-mcp``: the server on standard input and output, or over HTTP."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from mcp.server.transport_security import TransportSecuritySettings

from glitnir_mcp.errors import GameError
from glitnir_mcp.limits import Limits
from glitnir_mcp.server import create_server
from glitnir_mcp.store import Store


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="glitnir-mcp",
        description="A 5e SRD 5.2 rules referee for AI chat apps, over MCP.",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.environ.get("GLITNIR_MCP_DATA_DIR", Path.home() / ".glitnir-mcp")),
        help="where campaigns are saved (default: ~/.glitnir-mcp, or GLITNIR_MCP_DATA_DIR)",
    )
    parser.add_argument(
        "--http",
        action="store_true",
        help="serve many players over HTTP at /mcp instead of one app over stdio",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8030)
    parser.add_argument(
        "--public-host",
        action="append",
        default=[],
        metavar="NAME",
        help="a host name players reach the HTTP server by; repeat for more than one",
    )
    parser.add_argument(
        "--calls-per-minute", type=int, default=60, help="HTTP: for each campaign (default: 60)"
    )
    parser.add_argument(
        "--campaigns-per-minute",
        type=int,
        default=30,
        help="HTTP: new campaigns, everyone together (default: 30)",
    )
    upkeep = parser.add_mutually_exclusive_group()
    upkeep.add_argument(
        "--rulings",
        action="store_true",
        help="list the rulings assistants made instead of the rules, by SRD entry, and stop",
    )
    upkeep.add_argument(
        "--export", metavar="CODE", help="print everything kept about a campaign, and stop"
    )
    upkeep.add_argument("--delete", metavar="CODE", help="delete a campaign for good, and stop")
    return parser


def main() -> None:
    args = _parser().parse_args()
    # Standard output belongs to the protocol; the log goes to standard error.
    # Only this package's own lines: the SDK's name what a call was given, and
    # the engine repeats its notes on every replay of a fight.
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("glitnir_mcp").setLevel(logging.INFO)
    logging.getLogger("dnd5e_engine").setLevel(logging.ERROR)
    store = Store(args.data_dir / "campaigns.db")
    if args.rulings:
        for rule, text in store.rulings():
            sys.stdout.write(f"{rule or 'no rule'}\t{text}\n")
        return
    if args.export or args.delete:
        try:
            if args.export:
                sys.stdout.write(store.export(args.export) + "\n")
            else:
                sys.stdout.write(f"Deleted '{store.delete(args.delete)}'.\n")
        except GameError as error:
            sys.exit(str(error))
        return
    if not args.http:
        create_server(store).run("stdio")
        return
    limits = Limits(
        calls_per_minute=args.calls_per_minute, campaigns_per_minute=args.campaigns_per_minute
    )
    local = ["127.0.0.1", "localhost"]
    create_server(store, limits).run(
        "streamable-http",
        host=args.host,
        port=args.port,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[*(f"{name}:*" for name in local), *args.public_host],
            allowed_origins=[
                *(f"http://{name}:*" for name in local),
                *(f"https://{name}" for name in args.public_host),
            ],
        ),
    )


__all__ = ["main"]
