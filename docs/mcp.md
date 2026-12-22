# glitnir-mcp: a rules referee for AI chat apps

`glitnir-mcp` connects the Nat20 rules engine to an AI chat app through the
[Model Context Protocol](https://modelcontextprotocol.io). The assistant tells the story.
The server rolls the dice, does the arithmetic, runs the fights and remembers the
characters between chats.

It is not on PyPI yet, so it runs from a checkout of this repository. Install
[uv](https://docs.astral.sh/uv/) first.

## Connect an app

**Claude Code**

```bash
claude mcp add glitnir -- uv run --directory /path/to/nat20 --package glitnir-mcp glitnir-mcp
```

**Claude Desktop**, and other apps that read the same settings file
(Settings, Developer, Edit Config):

```json
{
  "mcpServers": {
    "glitnir": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/nat20", "--package", "glitnir-mcp", "glitnir-mcp"]
    }
  }
}
```

If the app can't find `uv`, give its full path as the command. Then ask for a game: "Start
a campaign. I want to play a dwarf cleric."

## The tools

| Tool | What it does |
|------|--------------|
| `start_campaign` | Begins a campaign and returns its code |
| `get_campaign` | Shows the characters and any fight in progress |
| `add_character` | Builds a character from species, class, scores and choices, or replaces one to level up |
| `search_srd`, `get_srd_entry` | Finds and reads SRD entries |
| `roll_dice` | Rolls any dice |
| `make_check` | Rolls a skill check, an ability check or a saving throw from the sheet |
| `change_hp` | Damages or heals a character outside a fight |
| `cast_or_use` | Spends a spell slot, a charge or a potion outside a fight, and gives the rules text to apply |
| `take_rest` | Gives a Short or Long Rest |
| `start_fight` | Starts a fight against SRD monsters |
| `fight_action` | Takes one action for the character whose turn it is |
| `end_fight` | Closes a fight that the foes flee or give up |

The server plays the monsters, their Legendary Actions and death saves. It asks for an
action only when a player has something to choose.

## Campaigns

A campaign's code is the only way back to it, and anyone who has it can play. The database
keeps a hash of the code, never the code, so a lost code can't be recovered.

Campaigns are saved in `~/.glitnir-mcp/campaigns.db`. Change the folder with `--data-dir` or
`GLITNIR_MCP_DATA_DIR`.

A fight is saved as its starting point, a dice seed and the actions taken, and each call
plays it back. It survives a restart. It doesn't survive an update of the engine or the
dataset, because the same dice could then give another result. The next action closes the
fight, and the characters keep what they had after the last one.

## Serving over HTTP

```bash
uv run --package glitnir-mcp glitnir-mcp --http --port 8030 --public-host rules.example.com
```

- `--host` and `--port`: where to listen, `127.0.0.1:8030` by default. Put a proxy with
  HTTPS in front of it.
- `--public-host`: the name players reach the server by. A request for any other name is
  refused.
- `--calls-per-minute`: calls for each campaign, 60 by default.
- `--campaigns-per-minute`: new campaigns, everyone together, 30 by default.

The limits are counted in memory by one process. The log has one line for each call, with
the tool, the outcome, the time and part of the campaign's hash. It never has the code or
what was said.

## What isn't covered

- Ready actions, optional reactions such as Shield, and moving a Hunter's Mark. Opportunity
  Attacks are taken for you.
- What a spell does outside a fight. `cast_or_use` spends the slot and gives the text, and
  the assistant applies it.
- Damage in a fight that no creature deals, such as a falling tree.
- Temporary Hit Points and lasting effects don't carry from one fight to the next.
- Experience points, treasure and homebrew content.
- About 65 spell effects, such as Vicious Mockery's Disadvantage, and the spells and items the
  engine doesn't resolve. They are accepted, and the reply gives their text for the assistant to
  apply. The [capability matrix](capabilities.md) lists what resolves.

## License

The code is MIT. The rules text comes from `dnd5e-srd-data`: it includes material from the
System Reference Document 5.2 by Wizards of the Coast LLC, licensed under CC-BY-4.0. Not
affiliated with or endorsed by Wizards of the Coast.
