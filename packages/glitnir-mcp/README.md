# glitnir-mcp

A 5e SRD 5.2 rules referee for AI chat apps, over the
[Model Context Protocol](https://modelcontextprotocol.io), built on the
[Glitnir](https://github.com/tapestria/nat20) rules engine. The assistant tells the story.
This server rolls the dice, does the arithmetic, runs the fights and remembers the
characters between chats.

**Play now, with nothing to install:** add `https://mcp.tapestria.quest/mcp` to Claude as a connector.
[Play with Claude](https://glitnir.tapestria.quest/play/) shows how, and has prompts to begin with.
It is free. Campaigns need an account, rules questions and dice don't.

**To run it yourself:** it isn't on PyPI yet. It runs from a checkout of this repository:

```bash
uv run --package glitnir-mcp glitnir-mcp          # one app on this machine, over stdio
uv run --package glitnir-mcp glitnir-mcp --http   # over HTTP, at http://127.0.0.1:8030/mcp
```

With the `meaning` extra and a small model, the searches also find entries by what a query
means:

```bash
uv run --package glitnir-mcp --extra meaning glitnir-mcp --fetch-model   # once
uv run --package glitnir-mcp --extra meaning glitnir-mcp
```

[The documentation](https://glitnir.tapestria.quest/mcp/) covers connecting an app,
the twenty-one tools, two more for a public server with accounts, how fights are saved and what
isn't covered.

## Development

```bash
uv sync --extra dev
make check
```

`tests/test_every_monster.py` fights every SRD monster and takes about two minutes. Leave
it out with `--ignore tests/test_every_monster.py` while you work.

The tests of what the search model finds are skipped until `uv run glitnir-mcp --fetch-model` has
put it into its usual folder. CI fetches it.

`entry_vectors.npz` holds what a larger model made of each SRD entry, for the search by meaning.
When an entry's text changes, a test fails and names it. Then run `make vectors`, which encodes the
changed entries again. The first time it downloads that model, 436 MB.

The rules text comes from [`dnd5e-srd-data`](https://pypi.org/project/dnd5e-srd-data/),
which is licensed CC-BY-4.0 from the System Reference Document 5.2 by Wizards of the Coast
LLC, and so are the entry vectors made from it. The search model is under Apache-2.0 and isn't part
of this package: see [LICENSES.md](https://github.com/tapestria/nat20/blob/main/LICENSES.md). Not
affiliated with or endorsed by Wizards of the Coast.

---

Part of [Glitnir](https://github.com/tapestria/nat20), the rules engine behind
[Tapestria](https://tapestria.quest), an AI-run tabletop RPG set in a persistent
dark-fantasy world that every player shares.
