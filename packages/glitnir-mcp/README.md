# glitnir-mcp

A 5e SRD 5.2 rules referee for AI chat apps, over the
[Model Context Protocol](https://modelcontextprotocol.io), built on the
[Glitnir](https://github.com/tapestria/nat20) rules engine. The assistant tells the story.
This server rolls the dice, does the arithmetic, runs the fights and remembers the
characters between chats.

Not on PyPI yet. It runs from a checkout of this repository:

```bash
uv run --package glitnir-mcp glitnir-mcp          # one app on this machine, over stdio
uv run --package glitnir-mcp glitnir-mcp --http   # over HTTP, at http://127.0.0.1:8030/mcp
```

[The documentation](https://tapestria.github.io/nat20/mcp/) covers connecting an app,
the seventeen tools, how fights are saved and what isn't covered.

## Development

```bash
uv sync --extra dev
make check
```

`tests/test_every_monster.py` fights every SRD monster and takes about two minutes. Leave
it out with `--ignore tests/test_every_monster.py` while you work.

The rules text comes from [`dnd5e-srd-data`](https://pypi.org/project/dnd5e-srd-data/),
which is licensed CC-BY-4.0 from the System Reference Document 5.2 by Wizards of the Coast
LLC. Not affiliated with or endorsed by Wizards of the Coast.

---

Part of [Glitnir](https://github.com/tapestria/nat20), the rules engine behind
[Tapestria](https://tapestria.quest), an AI-run tabletop RPG set in a persistent
dark-fantasy world that every player shares.
