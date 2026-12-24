# glitnir-mcp: a rules referee for AI chat apps

`glitnir-mcp` connects the Glitnir rules engine to an AI chat app through the
[Model Context Protocol](https://modelcontextprotocol.io). The assistant tells the story.
The server rolls the dice, does the arithmetic, runs the fights and remembers the
characters between chats.

This page is for running the server yourself. To play without installing anything, see
[Play with Claude](play.md).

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
| `add_character` | Builds a character from species, class, scores and choices, or replaces one to correct or finish it: see [Making a character](#making-a-character) |
| `level_up` | Gives a character its next level: see [Gaining a level](#gaining-a-level) |
| `search_srd` | Finds SRD entries by name or by what they are, and monsters by type and Challenge Rating |
| `get_srd_entry` | Reads an SRD entry in full |
| `roll_dice` | Rolls any dice |
| `make_check` | Rolls a skill check, an ability check or a saving throw from the sheet |
| `change_hp` | Damages or heals a character outside a fight |
| `cast_or_use` | Spends a spell slot, a charge or a potion outside a fight, and gives the rules text to apply |
| `change_inventory` | Adds and removes items and gold, puts on armor, attunes to magic items |
| `find_items` | Finds the SRD's items and the campaign's own by name or by what they do, and lists them by kind, rarity and price |
| `create_item` | Makes a new item for the campaign |
| `find_monsters` | Finds the SRD's monsters and the campaign's own by name or by what they are, and lists them by type and Challenge Rating |
| `create_monster`, `remove_monster` | Makes a new monster for the campaign from an SRD stat block, or takes it away |
| `take_rest` | Gives a Short or Long Rest |
| `start_fight` | Starts a fight against SRD monsters and the campaign's own, on a map from the library |
| `fight_action` | Takes one action for the character whose turn it is |
| `end_fight` | Closes a fight that the foes flee or give up |
| `make_ruling` | Changes a creature by the assistant's own decision. A last resort: see [Rulings](#rulings) |

A server [with accounts](#accounts) has two more:

| Tool | What it does |
|------|--------------|
| `list_campaigns` | Lists the campaigns of the player's account, the last played first |
| `delete_campaign` | Deletes a campaign for good, after its exact name is given as a check |

The server plays the monsters, their Legendary Actions and death saves. It asks for an
action only when a player has something to choose.

## Search by meaning

`search_srd`, `find_items` and `find_monsters` go by the words of an entry, and put misspelled names
right. They can also go by what a search means, so that "fix a broken vase" finds Mending and "a
blade that burns" finds the Flame Tongue. This is optional, because it takes a
language model: a 24 MB download that runs on the server's own processor. No search leaves the
server.

Fetch the model once, then start the server. Both take the `meaning` extra, which adds about 150 MB of
libraries to the installation:

```bash
uv run --package glitnir-mcp --extra meaning glitnir-mcp --fetch-model
uv run --package glitnir-mcp --extra meaning glitnir-mcp
```

- The model goes into the folder `search-model` next to the campaigns. Change that with
  `--model-dir` or `GLITNIR_MCP_MODEL_DIR`, for example to put it into a container image.
- `--fetch-model` downloads one fixed revision from Hugging Face and checks each file against its
  known SHA-256. Run again, it fetches only what is missing or damaged. The server itself never
  downloads anything.
- The first lines of the log say how the search goes. Without the model, or with a broken one, the
  server starts all the same, goes by words and says why.
- It takes about 100 MB more memory and a second more at the start.
- `find_items` and `find_monsters` read a campaign's own entries too. The server reads each of them at
  the first search that goes by meaning, and again after a restart: about a tenth of a second for a
  monster. The other players' calls go on meanwhile.

Both ways count together, and an exact name always comes first. An entry that has none of the words
is marked. When no entry has any word of the search as it was written, the reply says that its list is
a guess. With or without the model, it also says so when no entry has all of the words: the SRD
may not have what was asked for.

`find_items` and `find_monsters` show the names that fit first. When there are none, they say so and list what
comes nearest. When even that looks like a guess, the reply says that nothing fits before it suggests
making a new item or monster.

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

## Making a character

`add_character` takes the choices the player has made so far. The sheet that comes back lists what is
still to choose, with the options or where to find them: skills and from which list, the background
and its ability score increases, the subclass, feats, Fighting Styles, Weapon Mastery, spells,
starting equipment or gold. The assistant asks the player and calls again with every choice. `level_up`
can fill most of the gaps too. An unfinished character can play.

What is checked:

- The six ability scores are whole numbers from 3 to 20 before increases, and come with the way they
  were made: standard array, point buy, rolled, or a house rule. The first two are proved, and a
  rolled score is 18 at most. The server doesn't roll them itself.
- Nobody has more skills, feats, styles, cantrips or prepared spells than the build gives, and class
  skills are on the class's list. Spells are of a level the class can prepare. Those that come by
  themselves, from a subclass or a species for example, take no place and are always ready to cast.
- With more than one class, each one's primary ability is 13 or more.

The SRD data has no spell lists for the classes, so nothing checks that a spell is on the right one.
The reply says so.

Spells that come from a class, a subclass, a species or a feat are on the sheet and ready in a
fight, with the ability they are cast with. The casts that cost no slot are counted on the sheet, or
marked as at will: a Ranger's Hunter's Mark, a Paladin's Divine Smite, a Warlock's Armor of Shadows. A
Druid of the Circle of the Land picks the land, as `land:arid`, and a species with spells the ability
for them, as `lineage-ability:wisdom`.

A table can want what the rules refuse. The assistant then says the table's rule in `house_rule`. The
sheet shows it, and it stays on the campaign among the [rulings](#rulings), with what it allowed. It
opens what the server counts, not what the rules engine can't play, such as a score raised above 20.

Hit Points above level 1 are the fixed values, or dice that the server rolls. The sheet lists the
results, and a correction keeps them.

## Gaining a level

`level_up` raises one character by one level. Belongings, money, wounds, and spent spell slots and
uses stay as they are. When the level brings choices, the first call is refused and lists each one
with its options, so that the assistant can ask the player: a subclass, a feat or higher ability
scores, cantrips and prepared spells, the Wizard's spellbook, Expertise, Weapon Mastery, Metamagic,
Eldritch Invocations, Wild Shape forms. It also says what the class lets the player swap at a new
level, such as a Sorcerer's cantrip or a Fighter's Fighting Style.

Hit Points go up by the fixed value, or by a die that the server rolls if the player prefers.
`house_rule` works here as it does for a new character, and a pick that a house rule once allowed
takes no place at a later level.

In a fight, Wild Shape takes only the forms picked for the character. Someone added without any can
take every form the rules allow. Weapon Mastery works the same way: with the kinds of weapons picked,
or with every kind the class could pick while none is. A homebrew weapon counts as the ordinary one
it is based on.

A character can take levels in another class when both classes' primary abilities are 13 or more.
The rules engine keeps one subclass and one spellcasting ability for each character. So the server
refuses a level that would bring a second subclass, and a new class that casts with another ability
than the first.

A few choices aren't kept, and the reply names them: languages, tools and a Hunter's options. The
server doesn't know which class's list a spell is on, so the assistant checks that. It keeps each
option once, so a Warlock can't take Agonizing Blast, Eldritch Spear, Repelling Blast or Lessons of
the First Ones a second time, as the SRD allows.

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
to one campaign and never show up in another. They are not SRD content, and lists, sheets and
fights mark them as homebrew.

About 20 SRD items have a lasting effect that isn't applied, or only in part, such as a Ring of
Resistance, whose damage type is the storyteller's to choose. The server says so when a character
gets one.

## Monsters

`create_monster` makes a monster for the campaign. It starts from an SRD stat block and changes
what the assistant names. Everything else stays as it was, size and Proficiency Bonus included.
Then `start_fight` takes it like any other foe, beside SRD ones.

What can change, and works in fights:

- Name, creature type, Hit Points, Armor Class, walking and flying speed.
- Ability scores, with the attacks, saving throws and most save DCs that follow from them.
- Saving throw proficiencies, damage Resistances, Immunities and Vulnerabilities, and conditions
  it is immune to.
- Added traits: Legendary Resistance, Magic Resistance, Pack Tactics, Undead Fortitude and
  Regeneration.
- Its attacks, melee or ranged, with up to six in a turn. A monster with both kinds makes any mix
  of the ones that reach.
- Saving throw effects that deal damage, such as a breath weapon or a burst. Each has a
  Recharge. They replace the SRD monster's own, Legendary Actions with a saving throw included.
- Traits and actions of the SRD monster that it goes without, along with any that use them.

The sheet says which SRD monster it is based on, and marks each trait and action that the rules
don't play as the storyteller's. The description is the storyteller's too, and so is any condition
an attack causes. The SRD data doesn't say how to rate a monster, so a changed one shows no
Challenge Rating, only the one its base had. The limits are about where the strongest SRD monsters
are.

A monster can be corrected by making it again under the same name, or removed, but not while it is
in a fight. Like items, monsters belong to one campaign, and lists, sheets and fights mark them as
homebrew. A character can't take the form of one with Wild Shape or Polymorph, because the rules
choose forms by Challenge Rating.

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

The [house rules](#making-a-character) of characters are listed with them.

Rulings about an SRD rule name that rule, because a rule that needs one is a gap to fix here.
Whoever runs the server can list them all, by rule and without campaign codes. The list shows the
reasons the assistants wrote:

```bash
uv run --package glitnir-mcp glitnir-mcp --rulings
```

## Campaigns

A campaign's code is the only way back to it, and anyone who has it can play. The database
keeps a hash of the code, never the code, so a lost code can't be recovered. A server
[with accounts](#accounts) works differently: there a campaign opens only for its owner.

Campaigns are saved in `~/.glitnir-mcp/campaigns.db`. Change the folder with `--data-dir` or
`GLITNIR_MCP_DATA_DIR`.

A fight is saved as its starting point, a dice seed and the actions taken, and each call
plays it back. It survives a restart. It doesn't survive an update of the engine or the
dataset, because the same dice could then give another result. The next action closes the
fight, and the characters keep what they had after the last one.

Copy the folder before you update the server. An older version opens campaigns that a newer one
saved, but its first save of a campaign drops what it doesn't know, such as homebrew monsters.

An update can also check a choice that wasn't checked before, and then refuse a character it
once accepted. `get_campaign` names the character, says why and shows what is saved, so that the
assistant can repair it with `add_character`. The other characters can play on. The same goes for a
homebrew item or monster whose base the SRD no longer has: `get_campaign` names it, and it works again
once it is made anew.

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
- `--calls-per-minute`: calls for each campaign, or for each account when there are
  [accounts](#accounts), 60 by default. It doesn't count `search_srd`, `get_srd_entry` and
  `roll_dice`, which need no campaign, so on a public server let the proxy limit calls by address.
- `--campaigns-per-minute`: new campaigns, everyone together, 30 by default. It has no effect
  with accounts.

The limits are counted in memory by one process. The log has one line for each call, with
the tool, the outcome, the time and part of the campaign's hash. It never has the code or
what was said. A call with arguments that the tool doesn't take, such as a name that is too long,
is turned away before that: it isn't counted or logged.

## Accounts

Without accounts, whoever has a campaign's code can play it. A public server can ask players to
sign in instead, and then each campaign opens only for the account that began it:

```bash
uv run --package glitnir-mcp glitnir-mcp --http --public-url https://rules.example.com/mcp \
  --sign-in-issuer https://id.example.com
```

- `--public-url`: the full address players connect to. The server answers to the name in it, so
  `--public-host` is only for other names.
- `--sign-in-issuer`: the OAuth service that keeps the accounts, written exactly as the `iss` of
  its tokens. The server only checks tokens and holds no secret of that service.

The two go together: the server doesn't start with only one of them, or with an empty one.

`search_srd`, `get_srd_entry` and `roll_dice` stay open to everyone. A call to any other tool
without an account gets a 401 that tells the app where to sign in, as the
[MCP authorization specification](https://modelcontextprotocol.io/specification/latest/basic/authorization)
describes. The app finds the details at `/.well-known/oauth-protected-resource/mcp`, so a proxy in
front of the server must pass that address on too.

The service must sign access tokens in the form of
[RFC 9068](https://www.rfc-editor.org/rfc/rfc9068), with RS256 and the type `at+jwt`, and publish
its keys at `/.well-known/jwks.json` under the issuer's address. The audience (`aud`) must be the
`--public-url`. The server asks for one permission, `openid`, and keeps nothing about a player but
the account's id (`sub`). It also keeps each campaign's code, because `list_campaigns` shows it: here
the code opens nothing by itself.

An account can have 50 campaigns, each with a name of its own. Campaigns that began without
accounts stay in the database, but they open only on a server without sign-in, and one that has an
owner never opens there.

When a player asks for a copy of everything or wants it all gone, use the account's id:

```bash
uv run --package glitnir-mcp glitnir-mcp --export-account ID
uv run --package glitnir-mcp glitnir-mcp --delete-account ID
```

`--export` and `--delete` refuse a campaign that has an owner. An app that is signed in can begin a
new campaign until its token runs out, so when an account closes, delete its campaigns once more
after that.

## What isn't covered

- Ready actions, optional reactions such as Shield and Counterspell, and moving a Hunter's Mark.
  Opportunity Attacks are taken for you. A cast that would only waste its slot is refused.
- What a spell does on later turns, such as Call Lightning's next bolts or a wall's damage to who
  enters it. The reply says so when the spell is cast. A Spiritual Weapon does attack again.
- True Strike, Sorcerous Burst, Delayed Blast Fireball and Phantasmal Killer. A fight refuses them
  before a slot is spent.
- What a spell does outside a fight. `cast_or_use` spends the slot and gives the text, and
  the assistant applies it. Mage Armor cast before a fight doesn't count in it.
- Features that let a class cast more, such as Arcane Recovery, Magical Cunning and Natural Recovery.
- Damage in a fight that no creature deals, such as a falling tree, other than by
  [rulings](#rulings).
- Temporary Hit Points and lasting effects don't carry from one fight to the next.
- Changing prepared spells, weapon masteries or Wild Shape forms after a Long Rest, other than by
  adding the character again with `replaces`.
- Experience points, and homebrew spells and classes.
- People who aren't in the party. An SRD stat block can stand in for one in a fight, but the server
  keeps nothing about them afterwards.
- Fights use the maps listed above. An assistant can't draw its own, and height, light and doors
  that open or close aren't part of them.
- About 65 spell effects, such as Vicious Mockery's Disadvantage, some of what others change, such
  as Haste's additional action, and the spells and items the engine doesn't resolve. They are accepted, and the reply gives their text for the assistant to
  apply. The [capability matrix](capabilities.md) lists what resolves.

## License

The code is MIT. The optional search model, MongoDB's
[mdbr-leaf-ir](https://huggingface.co/MongoDB/mdbr-leaf-ir), is under Apache-2.0 and isn't part of
the package. The rules text comes from `dnd5e-srd-data`: it includes material from the
System Reference Document 5.2 by Wizards of the Coast LLC, licensed under CC-BY-4.0. Not
affiliated with or endorsed by Wizards of the Coast.
