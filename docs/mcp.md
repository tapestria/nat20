# glitnir-mcp: a rules referee for AI chat apps

`glitnir-mcp` connects the Glitnir rules engine to an AI chat app through the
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
| `change_inventory` | Adds and removes items and gold, puts on armor, attunes to magic items |
| `find_items` | Browses the SRD's items and the campaign's own, by name, kind, rarity and price |
| `create_item` | Makes a new item for the campaign |
| `take_rest` | Gives a Short or Long Rest |
| `start_fight` | Starts a fight against SRD monsters, on a map from the library |
| `fight_action` | Takes one action for the character whose turn it is |
| `end_fight` | Closes a fight that the foes flee or give up |
| `make_ruling` | Changes a creature by the assistant's own decision. A last resort: see [Rulings](#rulings) |

The server plays the monsters, their Legendary Actions and death saves. It asks for an
action only when a player has something to choose.

## Maps

`start_fight` takes the map closest to the scene:

| Map | What it offers |
|---|---|
| `open-field` | Nothing in the way. `distance_ft` says how far apart the sides start |
| `forest-road` | Trees and brush, with foes on both sides of a road |
| `river-crossing` | A river to wade through, or a narrow bridge to hold |
| `cave` | Two chambers, a gap between them and a long way round |
| `dungeon-rooms` | Two rooms, doorways and a corridor |
| `temple-hall` | Pillars, rubble and an altar |
| `tavern` | Tables, a counter and a kitchen |
| `town-street` | Houses, alleys, a cart and a stall |
| `camp` | Tents and a palisade with a gate |

Walls block movement and sight. Low things such as tables give half cover, and rough ground costs
double movement. Monsters find their way round. Every reply in a fight draws the map, with a
capital letter for each hero and a small one for each foe.

## Items

A character's things and money are part of the saved sheet. Armor that isn't worn waits in the
pack. What a worn or attuned magic item changes shows on the sheet and counts in checks and
fights: Armor Class, ability scores, saving throws, spell attacks, Resistances, senses.

The assistant can make items of its own with `create_item`. They work like the SRD's, because
they are built from the same parts:

- A weapon or armor takes an ordinary one as its base, and can add a bonus of up to +3. A weapon
  can also add damage dice, such as 1d6 fire.
- Any item can raise Armor Class, saving throws, spell attacks or an ability score, or give
  Resistance, for as long as it is carried.
- An item can heal, or cast an SRD spell, once or a number of times each day.

Anything else in an item's description is story, and the assistant applies it. The items belong
to one campaign and never show up in another. They are not SRD content.

About 20 SRD items have a lasting effect that isn't applied, or only in part, such as a Ring of
Resistance, whose damage type is the storyteller's to choose. The server says so when a character
gets one.

## Rulings

Sometimes the rules engine can't decide: a chandelier falls on the ogre, or a spell does something
the engine doesn't resolve. `make_ruling` then lets the assistant deal damage, heal, or start or end
a condition. It is a last resort, and it always shows:

- The server rolls the dice. The assistant can't name a number of Hit Points.
- Rulings need a reason, which the players read. The reply marks each one "not from the rules
  engine", the end of the fight lists it, and it stays on the campaign.
- A fight takes 5. Ending a condition doesn't count.
- The creature's Resistances and Immunities still apply.
- Outside a fight, rulings can only bring back a dead character, with 1 Hit Point.

Rulings about an SRD rule name that rule, because a rule that needs one is a gap to fix here.
Whoever runs the server can list them all, by rule and without campaign codes. The list shows the
reasons the assistants wrote:

```bash
uv run --package glitnir-mcp glitnir-mcp --rulings
```

## Campaigns

A campaign's code is the only way back to it, and anyone who has it can play. The database
keeps a hash of the code, never the code, so a lost code can't be recovered.

Campaigns are saved in `~/.glitnir-mcp/campaigns.db`. Change the folder with `--data-dir` or
`GLITNIR_MCP_DATA_DIR`.

A fight is saved as its starting point, a dice seed and the actions taken, and each call
plays it back. It survives a restart. It doesn't survive an update of the engine or the
dataset, because the same dice could then give another result. The next action closes the
fight, and the characters keep what they had after the last one.

When a player asks for a copy of their campaign or wants it gone, whoever runs the server can do
either with the campaign's code:

```bash
uv run --package glitnir-mcp glitnir-mcp --export 2345-6789-abcd-efgh
uv run --package glitnir-mcp glitnir-mcp --delete 2345-6789-abcd-efgh
```

`--export` prints everything kept about the campaign, as JSON. `--delete` removes it from the
database for good, also while the server is running. Backups you made of the file still have it.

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
- Damage in a fight that no creature deals, such as a falling tree, other than by
  [rulings](#rulings).
- Temporary Hit Points and lasting effects don't carry from one fight to the next.
- Experience points, and homebrew monsters, spells and classes.
- People who aren't in the party. An SRD stat block can stand in for one in a fight, but the server
  keeps nothing about them afterwards.
- Fights use the maps listed above. An assistant can't draw its own, and height, light and doors
  that open or close aren't part of them.
- About 65 spell effects, such as Vicious Mockery's Disadvantage, and the spells and items the
  engine doesn't resolve. They are accepted, and the reply gives their text for the assistant to
  apply. The [capability matrix](capabilities.md) lists what resolves.

## License

The code is MIT. The rules text comes from `dnd5e-srd-data`: it includes material from the
System Reference Document 5.2 by Wizards of the Coast LLC, licensed under CC-BY-4.0. Not
affiliated with or endorsed by Wizards of the Coast.
