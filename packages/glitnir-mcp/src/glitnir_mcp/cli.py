"""``glitnir-mcp``: the server on standard input and output, or over HTTP."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings

from glitnir_mcp.allowance import Allowance
from glitnir_mcp.campaign import MAX_LIVING
from glitnir_mcp.errors import GameError
from glitnir_mcp.limits import Limits
from glitnir_mcp.map_server import LEAST_KEY, MapServer
from glitnir_mcp.pages import PATH, SIGNED_IN, add_pages
from glitnir_mcp.search_model import SEARCH_MODEL, ModelError, check_extra, fetch, load
from glitnir_mcp.server import create_server
from glitnir_mcp.signin import Issuer, add_sign_in, address
from glitnir_mcp.store import MOST_CAMPAIGNS, Store
from glitnir_mcp.visiting import Door

if TYPE_CHECKING:
    from glitnir_mcp.meaning import Meaning

_LOGGER = logging.getLogger("glitnir_mcp")
# The longest call the tools take, a new character with every pick, is far below it. The
# SDK would read 4 MB, and a few such requests at once fill a small server's memory.
_MOST_BYTES = 256 * 1024
# From the environment: other programs can read a command line.
_MAPS_KEY = "GLITNIR_MCP_MAPS_KEY"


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
        "--model-dir",
        type=Path,
        default=os.environ.get("GLITNIR_MCP_MODEL_DIR"),
        help="where the search model is (default: search-model in the data folder, or "
        "GLITNIR_MCP_MODEL_DIR)",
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
        help="HTTP: a host name players reach the server by, besides the one in --public-url; "
        "repeat for more than one",
    )
    parser.add_argument(
        "--sign-in-issuer",
        type=address,
        metavar="URL",
        help="HTTP: the sign-in service that keeps the players' accounts. With it, a campaign "
        "opens only for its owner. Needs --public-url",
    )
    parser.add_argument(
        "--public-url",
        type=address,
        metavar="URL",
        help="HTTP: the full address players connect to, such as https://rules.example.com/mcp. "
        "Needs --sign-in-issuer",
    )
    parser.add_argument(
        "--pages-client-id",
        metavar="ID",
        help="HTTP with sign-in: gives each campaign a page that shows its fights live. ID is a "
        "public client at the sign-in service, by which players sign in there",
    )
    parser.add_argument(
        "--maps-url",
        metavar="URL",
        help="HTTP with sign-in: the address of a map server on a private network. Its tools are "
        "offered beside this server's, and a fight can take place on its maps. Its key is in "
        "GLITNIR_MCP_MAPS_KEY",
    )
    parser.add_argument(
        "--calls-per-minute",
        type=int,
        default=60,
        help="HTTP: for each account, or each campaign without sign-in (default: 60)",
    )
    parser.add_argument(
        "--campaigns-per-minute",
        type=int,
        default=30,
        help="HTTP without sign-in: new campaigns, everyone together (default: 30)",
    )
    parser.add_argument(
        "--campaigns-per-account",
        type=int,
        choices=range(1, MOST_CAMPAIGNS + 1),
        metavar="N",
        help=f"with sign-in: campaigns an account can keep, 1 to {MOST_CAMPAIGNS}",
    )
    parser.add_argument(
        "--living-per-campaign",
        type=int,
        choices=range(1, MAX_LIVING + 1),
        metavar="N",
        help=f"with sign-in: living characters in a campaign, 1 to {MAX_LIVING}",
    )
    parser.add_argument(
        "--unlimited-accounts",
        type=Path,
        metavar="FILE",
        help="accounts without the two limits above, one account id a line. If the file can't "
        "be read, nobody is limited",
    )
    parser.add_argument(
        "--limits-page",
        metavar="URL",
        help="the page a refusal for one of the two limits above names",
    )
    upkeep = parser.add_mutually_exclusive_group()
    upkeep.add_argument(
        "--fetch-model",
        action="store_true",
        help="download the model that lets the searches go by meaning too (24 MB), and stop. "
        "Needs the `meaning` extra",
    )
    upkeep.add_argument(
        "--rulings",
        action="store_true",
        help="list the rulings assistants made instead of the rules, by SRD entry, and stop",
    )
    upkeep.add_argument(
        "--export",
        metavar="CODE",
        help="print everything kept about a campaign without an owner, and stop",
    )
    upkeep.add_argument(
        "--delete", metavar="CODE", help="delete a campaign without an owner for good, and stop"
    )
    upkeep.add_argument(
        "--export-account", metavar="ID", help="print everything kept about an account, and stop"
    )
    upkeep.add_argument(
        "--delete-account",
        metavar="ID",
        help="delete all of an account's campaigns, homebrew and sign-ins for good, and stop",
    )
    return parser


def _upkeep(store: Store, args: argparse.Namespace) -> str | None:
    """What an option that does one thing and stops has to say, or None without one."""
    if args.rulings:
        return "".join(f"{rule or 'no rule'}\t{text}\n" for rule, text in store.rulings())
    if args.export is not None:
        return store.export(args.export) + "\n"
    if args.delete is not None:
        return f"Deleted '{store.delete(args.delete)}'.\n"
    if args.export_account is not None:
        return store.export_account(args.export_account) + "\n"
    if args.delete_account is not None:
        campaigns, homebrew = store.delete_account(args.delete_account)
        return f"Deleted {campaigns} campaigns and {homebrew} homebrew items and monsters.\n"
    return None


def _meaning(folder: Path) -> Meaning | None:
    """The search by meaning, or None where it isn't set up."""
    try:
        meaning = load(folder)
    except ModelError as error:
        _LOGGER.warning("the search goes by words alone: %s", error)
        return None
    _LOGGER.info("the search goes by words and meaning")
    return meaning


def _serve(store: Store, args: argparse.Namespace, meaning: Meaning | None) -> None:
    sign_in = args.sign_in_issuer is not None
    limits = Limits(
        calls_per_minute=args.calls_per_minute, campaigns_per_minute=args.campaigns_per_minute
    )
    local = ["127.0.0.1", "localhost"]
    hosts = [*(f"{name}:*" for name in local), *args.public_host]
    origins = [
        *(f"http://{name}:*" for name in local),
        *(f"https://{name}" for name in args.public_host),
    ]
    origin = ""
    if sign_in:
        public = urlsplit(str(args.public_url))
        origin = f"{public.scheme}://{public.netloc}"
        hosts.append(public.netloc)
        origins.append(origin)
    allowance = Allowance(
        campaigns=args.campaigns_per_account,
        living=args.living_per_campaign,
        unlimited=args.unlimited_accounts,
        page=args.limits_page,
    )
    maps = None
    if args.maps_url is not None:
        maps = MapServer(args.maps_url, os.environ[_MAPS_KEY])
    server = create_server(
        store,
        limits,
        accounts=sign_in,
        meaning=meaning,
        allowance=allowance,
        maps=maps,
        pages=None if args.pages_client_id is None else f"{origin}{PATH}",
    )
    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        max_request_body_size=_MOST_BYTES,
        transport_security=TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origins),
    )
    if sign_in:
        issuer = Issuer(args.sign_in_issuer)
        if args.pages_client_id is not None:
            add_pages(app, store, Door(issuer, args.pages_client_id, origin, SIGNED_IN))
        add_sign_in(
            app,
            issuer=issuer,
            public_url=args.public_url,
            max_body_size=_MOST_BYTES,
        )
    uvicorn.run(app, host=args.host, port=args.port, log_config=None)


def _check_maps(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.sign_in_issuer is None:
        parser.error("--maps-url needs --sign-in-issuer")
    if len(os.environ.get(_MAPS_KEY, "")) < LEAST_KEY:
        parser.error(f"--maps-url needs a key of {LEAST_KEY} characters or more in {_MAPS_KEY}")


def _check(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Refuse options that are half set."""
    # Half set, the server would be open to everyone by accident.
    if (args.sign_in_issuer is None) != (args.public_url is None):
        parser.error("--sign-in-issuer and --public-url go together: give both or neither")
    if args.sign_in_issuer is not None and not args.http:
        parser.error("--sign-in-issuer and --public-url need --http")
    if args.pages_client_id is not None and not (args.pages_client_id and args.sign_in_issuer):
        parser.error("--pages-client-id needs the client's id and --sign-in-issuer")
    if args.maps_url is not None:
        _check_maps(parser, args)
    limited = (args.campaigns_per_account, args.living_per_campaign) != (None, None)
    if limited and args.sign_in_issuer is None:
        parser.error("--campaigns-per-account and --living-per-campaign need --sign-in-issuer")
    if not limited and (args.unlimited_accounts, args.limits_page) != (None, None):
        parser.error(
            "--unlimited-accounts and --limits-page need --campaigns-per-account or "
            "--living-per-campaign"
        )


def main() -> None:
    parser = _parser()
    args = parser.parse_args()
    _check(parser, args)
    # Standard output belongs to the protocol; the log goes to standard error.
    # Only this package's own lines: the SDK's name what a call was given, and
    # the engine repeats its notes on every replay of a fight.
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("glitnir_mcp").setLevel(logging.INFO)
    logging.getLogger("dnd5e_engine").setLevel(logging.ERROR)
    models = args.model_dir or args.data_dir / "search-model"
    if args.fetch_model:
        try:
            check_extra()
            fetch(SEARCH_MODEL, models)
            load(models)
        except ModelError as error:
            sys.exit(str(error))
        sys.stdout.write(f"The search model is in {models}. Start the server again to use it.\n")
        return
    store = Store(args.data_dir / "campaigns.db")
    try:
        report = _upkeep(store, args)
    except GameError as error:
        sys.exit(str(error))
    if report is not None:
        sys.stdout.write(report)
    elif args.http:
        _serve(store, args, _meaning(models))
    else:
        create_server(store, meaning=_meaning(models)).run("stdio")


__all__ = ["main"]
