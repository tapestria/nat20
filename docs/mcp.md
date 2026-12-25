# Glitnir: RPG Tools

[Glitnir](https://glitnir.tapestria.quest/) is one connector for AI chat apps, over the
[Model Context Protocol](https://modelcontextprotocol.io). It is built on Doomring, the 5e
rules engine for Python. The assistant tells the story. The server rolls the dice, does the
arithmetic, runs the fights and remembers the characters.

Today it holds rules lookup, dice, characters, campaigns, items, monsters, NPCs, battle maps and
fights. A fight has a page that shows its map and follows it live: the assistant gives the link to
the player. The page is private until the player lets everyone with the link watch. More tools are
planned.

## Connect

Glitnir is a hosted service, so there is nothing to install. The
[Play page](https://glitnir.tapestria.quest/play/) shows how to connect Claude and start a game.
For now only Claude's own apps can sign in. Rules questions and dice need no account.

- Site: <https://glitnir.tapestria.quest/>
- Server: `https://mcp.tapestria.quest/mcp`

## The code

The server's code is in
[`packages/glitnir-mcp`](https://github.com/tapestria/doomring/tree/main/packages/glitnir-mcp),
under the MIT license. The
[package README](https://github.com/tapestria/doomring/blob/main/packages/glitnir-mcp/README.md)
lists the tools and what isn't covered, and has notes for developers.

The rules text includes material from the System Reference Document 5.2 and 5.2.1 by Wizards of
the Coast LLC, licensed under CC-BY-4.0. Not affiliated with or endorsed by Wizards of the Coast.
