"""``nat20-mcp``: the server on standard input and output, or over HTTP."""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

from mcp.server.transport_security import TransportSecuritySettings

from nat20_mcp.limits import Limits
from nat20_mcp.server import create_server
from nat20_mcp.store import Store


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nat20-mcp",
        description="A 5e SRD 5.2 rules referee for AI chat apps, over MCP.",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.environ.get("NAT20_MCP_DATA_DIR", Path.home() / ".nat20-mcp")),
        help="where campaigns are saved (default: ~/.nat20-mcp, or NAT20_MCP_DATA_DIR)",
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
    return parser


def main() -> None:
    args = _parser().parse_args()
    # Standard output belongs to the protocol; the log goes to standard error.
    # Only this package's own lines: the SDK's name what a call was given, and
    # the engine repeats its notes on every replay of a fight.
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("nat20_mcp").setLevel(logging.INFO)
    logging.getLogger("dnd5e_engine").setLevel(logging.ERROR)
    store = Store(args.data_dir / "campaigns.db")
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
