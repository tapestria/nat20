# glitnir-mcp

The server of [Glitnir: RPG Tools](https://glitnir.tapestria.quest/), a rules
referee for AI chat apps over the [Model Context Protocol](https://modelcontextprotocol.io).
It is built on [Doomring](https://doomring.tapestria.quest/), the 5e rules engine for Python.
The assistant tells the story. This server rolls the dice, does the arithmetic, runs the
fights and remembers the characters between chats.

Today it holds rules lookup, dice, characters, campaigns, items, monsters, NPCs, battle maps and
fights. More tools are planned.

Glitnir is a hosted service, so there is nothing to install. The
[Play page](https://glitnir.tapestria.quest/play/) shows how to connect Claude and start a game.
The address is `https://mcp.tapestria.quest/mcp`. For now only Claude's own apps can sign in.
Rules questions and dice need no account.

[What changed](https://github.com/tapestria/doomring/blob/main/packages/glitnir-mcp/CHANGELOG.md).
Notes on working on the code are under [Development](#development).

## The tools

| Tool | What it does |
|------|--------------|
| `start_campaign` | Begins a campaign and returns its code |
| `list_campaigns` | Lists the campaigns of the player's account, the last played first |
| `get_campaign` | Shows the characters, the [NPCs](#npcs) and any fight in progress |
| `delete_campaign` | Deletes a campaign for good, after its exact name is given as a check |
| `add_character` | Builds a character in one call or question by question, and corrects or finishes one: see [Making a character](#making-a-character) |
| `level_up` | Gives a character its next level: see [Gaining a level](#gaining-a-level) |
| `search_srd` | Finds SRD entries by name or by what they are, rules such as cover, falling or grappling among them, and monsters by type and Challenge Rating |
| `get_srd_entry` | Reads an SRD entry in full |
| `roll_dice` | Rolls any dice |
| `make_check` | Rolls a skill check, an ability check or a saving throw for heroes, NPCs and monsters, against a DC or another creature: see [Checks](#checks) |
| `change_hp` | Damages or heals a character or an NPC outside a fight |
| `cast_or_use` | Spends a spell slot, a charge or a potion outside a fight, and gives the rules text to apply |
| `change_inventory` | Adds and removes items and gold of characters and NPCs, puts on armor, attunes to magic items |
| `find_items` | Finds the SRD's items and [homebrew](#homebrew) by name or by what they do, and lists them by kind, rarity and price |
| `create_item` | Makes a new item |
| `find_monsters` | Finds the SRD's monsters and homebrew by name or by what they are, and lists them by type and Challenge Rating |
| `create_monster` | Makes a new monster from an SRD stat block |
| `save_npc` | Keeps or changes an [NPC](#npcs): a stat block with a name, an attitude and secrets |
| `remove_creation` | Removes a homebrew item, a homebrew monster or an NPC |
| `take_rest` | Gives a Short Rest or a Long Rest. NPCs take Long Rests only |
| `start_fight` | Starts a fight against SRD monsters, homebrew and NPCs, with allies at the party's side if there are any, on a [map](#maps) from the library or from `make_map` |
| `fight_action` | Takes one action for the character whose turn it is, on a creature or a place on the map: see [Places in a fight](#places-in-a-fight) |
| `end_fight` | Closes a fight that the foes flee or give up |
| `make_ruling` | Changes a creature by the assistant's own decision. A last resort: see [Rulings](#rulings) |

Six more are for battle maps. The hosted service doesn't offer them yet:

| Tool | What it does |
|------|--------------|
| `make_map` | Draws a battle map from a setting or from your description, with a picture, a code and a link |
| `change_map` | Changes a map and gives it a new code. The old map stays |
| `get_map` | Shows a map again |
| `save_map` | Keeps a map in your library under a name |
| `find_maps` | Lists the maps in your library |
| `delete_map` | Deletes a map for good, with its link |

Anyone with a map's link can look at it.

The server plays the monsters, their Legendary Actions and death saves. It asks for an
action only when a player has something to choose.

## Reactions

A character who has Shield or Counterspell ready is asked at the moment it matters, in the middle of
a monster's turn if need be. The fight stops there, and the reply says what happens, what the spell
would do and which slot it takes. The player decides, and `fight_action` with `react` or
`no_reaction` goes on from exactly that point.

| Spell | When the fight asks |
|-------|---------------------|
| Shield | An attack roll has hit, and 5 more Armor Class would make it a miss. Not for a natural 20, or a roll that hits anyway. Also when Magic Missile is cast at the character |
| Counterspell | A foe within 60 feet that the character can see casts a spell, on its turn or as a Legendary Action. The question names the spell |

Nobody is asked who has no slot or free cast left, has used the Reaction, is Incapacitated or has
another shape, or is raging. Nor does anyone counter a cast that takes "no spell components", such as a
Vampire's Charm. While a question is open the fight takes no other action and no
[rulings](#rulings), but `end_fight` can close it. The question is part of the saved fight, so it can wait for days.

Opportunity Attacks are taken for you when a foe leaves a character's reach, and use up the Reaction.
Hellish Rebuke is cast on the caster's own next turn instead of at once.

## Held by a grapple or a spell

`fight_action` with `escape_grapple` takes the action against a grapple, and against a spell whose
text gives one: Web, Entangle, Black Tentacles, Ensnaring Strike, Maze and a few more. The reply names
what holds the character, the check and its DC. `help` next to a companion wakes them from Sleep,
Eyebite or Hypnotic Pattern. A spell's saves come by themselves when its text asks for them: at the
end of each turn for Hold Person, after damage for Dominate Person.

## What a hit does besides damage

When the text of a monster's attack or save gives a condition, the fight applies it with the
limits the text sets: a Wolf's Bite knocks a Medium or smaller target Prone, a Crocodile's holds it
with an escape DC of 12, a Wyvern's Sting poisons until the wyvern's next turn, and a Basilisk's gaze
turns to stone whoever fails a second saving throw. Immunities count, except those from a Periapt of
Proof against Poison, a Berserker's Mindless Rage or a Paladin's Aura of Courage, which are the
assistant's to apply. What lasts for a time ends by itself. The Dwarf, Elf and Halfling traits against
Poisoned, Charmed and Frightened give Advantage on the saving throws. A homebrew monster keeps what the
attacks of its base do.

The rules choose what a monster does, by the numbers of its stat block: its Multiattack, or an ability
that is worth more just then. It breathes when that catches enough, shoots at who is far and hits who
is near, and uses an action for its condition while the target lacks it. Few actions are never used;
what only heals, protects or moves is one kind of them.

Of the heroes it can harm this turn, a monster goes for the one with the fewest Hit Points, and only
when it can harm nobody does it walk towards one farther off. So whoever stands in the only door or
in a corridor is fought. A monster that can throw or shoot may still aim past them at somebody weaker,
with Disadvantage. A monster that can harm nobody because a grapple or a spell holds it tries to escape.

No monster changes its form in a fight. A lycanthrope such as the Werewolf fights as its hybrid, which
can use all its actions, at the size and the Speed of its stat block; the faster Speed of its beast form
is for the assistant to tell. Others, such as the Imp or the Vampire, keep their true form.

Conditions aren't kept outside a fight. When one ends, the reply names those a character or an NPC
still has, and what becomes of someone Petrified is the story's.

The rest of such a text stays the assistant's, and the reply quotes it when the hit lands: a charge
("if the boar moved 20+ feet straight toward it"), a push, being swallowed, a web, a curse. The
[capability matrix](https://doomring.tapestria.quest/capabilities/#monsters) has the numbers.

## Checks

`make_check` rolls for anyone with a sheet or a stat block: a hero, an SRD monster or a homebrew
one. Several names roll one check each, and one who can't, being dead or out, doesn't stop
the others. The numbers include proficiency, magic items, features such as Reliable Talent or Danger
Sense, and armor. The reply names the bonuses it counted. A skill can go with another ability, such as
Strength with Intimidation.

The DC is a number the assistant chooses, or comes from another creature with `against`:

| `against_with` | The DC | For |
|---|---|---|
| `passive perception` | 10 plus the Perception modifier, and 5 more or less for Advantage or Disadvantage | Stealth. Hiding also takes a total of 15 or more. A watcher whose score is equal to the total or higher finds the one who hides. A Cloak of Elvenkind counts for both sides |
| `influence` | 15, or the monster's Intelligence score if that is higher | Deception, Intimidation, Performance, Persuasion and Animal Handling. A Friendly monster gives Advantage, a Hostile one Disadvantage: the assistant says so, and for an [NPC](#npcs) it is counted |
| `grapple` | 8 plus the Strength modifier and Proficiency Bonus. For a check to escape a monster whose attack grapples, the escape DC of that attack | A saving throw against a grapple or shove, or a check to escape |
| `spell` | The spell save DC | A saving throw against a spell |
| A skill or an ability | What the other side rolls | A contest, or a search for someone who hides now. Someone who hid before has a DC already: the total of their Stealth check, given as `dc` |

- SRD 5.2 has no opposed checks. In a contest the other side's total counts as the DC, so a tie is a
  success for the one the check is for. The reply says that this is the game master's call.
- When several roll against a creature, the reply counts who succeeds, and the game master decides what
  that means for the group.
- In a fight, a name means the creature in the fight with that name, then the SRD's own, and only then a
  creature with the word in its name: `wolf` is not the Dire Wolf.
- In a fight, conditions, Exhaustion, spells such as Bless or Guidance and a Wild Shape count too.
  `fight_action` hides, grapples, shoves and casts, because it also applies what follows, so
  `make_check` sends those there. A monster can hide with `make_check`, as `fight_action` is for the
  players' side. The Influence, Search and Study actions are only named in the reply: the check doesn't
  take them off the turn.
- Outside a fight, the server keeps Hit Points but no conditions and no Exhaustion. The assistant gives
  those as `disadvantage`, or counts them itself. Dice that a spell adds, such as Guidance, go in
  `bonus`: "1d4".
- What hangs on the scene is not counted, and the reply quotes it: a trait such as Sunlight Sensitivity,
  an item such as Eyes of the Eagle, and outside a fight a paladin's Aura of Protection for allies. In a
  fight, the aura counts for the allies within its reach.
- A sheet has no tool proficiencies. For a tool, `roll_dice` rolls the d20 with its bonus.

## Search by meaning

`search_srd`, `find_items` and `find_monsters` go by the words of an entry, and put misspelled names
right. They also go by what a search means, so that "fix a broken vase" finds Mending and "a blade
that burns" finds the Flame Tongue. A small language model does this on the server, so no search
leaves it.

The SRD and the model are in English, so a search in another language finds little. The tools say
that searches match English words. Homebrew is found by the name it was given.

Both ways count together, and an exact name always comes first. An entry that has none of the words
is marked. When no entry has any word of the search as it was written, the reply says that its list is
a guess. It also says so when no entry has all of the words: the SRD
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
| `crypt` | A nave between burial cells, with foes on both sides |
| `castle-courtyard` | A gate to force, and archers on a wall 10 ft up with two stairs |
| `ship-deck` | A main deck, a quarterdeck with two ladders to hold, and the sea around |
| `gorge-bridge` | A gorge nobody can climb into, a broad bridge and a narrow one |
| `mine` | A pit with a ramp at each end, and two tunnels round it |
| `swamp` | Mud, dry islands and a winding firm path in plain view |
| `rooftops` | Four roofs joined by planks, with the streets 15 ft below |
| `sewer` | Two narrow ledges, foul water between them and side tunnels |
| `arena` | Open sand with foes on every side |
| `throne-room` | A hall with guards behind pillars and a throne 10 ft up, for the foe named first |
| `tower-stairs` | A stair along the walls of a tower, up to a gallery 20 ft up |
| `hilltop-ruin` | Broken walls on a hill for the party to hold, with three ways up |

Walls block movement and sight. Low things such as tables give half cover, and rough ground costs
double movement. Monsters find their way round. Every reply in a fight draws the map, with a
capital letter for each hero and ally and a small one for each foe. The list below the map says who
stands on rough ground, because the letter hides it.

`start_fight` also takes the code or link of a map from `make_map`. Then:

- Walls and solid things such as pillars and trees block movement and sight. So do the thin walls
  between two rooms, which the reply draws as `|` and `-`.
- Doors, gates and arches stand open.
- Low furniture such as tables and beds gives half cover and can be crossed. Where it stands in water
  the reply draws it as `%`.
- Water, rubble, bushes, webs, lava and campfires cost double movement. Their harm isn't played.
- Light and traps aren't played either. `make_ruling` covers those.

Some built-in maps have ground at different heights, and one from `make_map` can have it too, such as
a tower, a gallery or a canal:

- The drawing counts steps of 5 ft up from the lowest bare ground, which is `.`, then `1`, `2` and so on.
  `^`, `v`, `<` and `>` are steps and point up. A line below it gives the heights in feet, and the
  lines of the creatures say who stands how high.
- Everyone goes up and down by the steps only. When an edge is in the way, the reply names the steps
  and how far it is by them. A push stops at the edge.
- Height counts as distance: someone 10 ft up right beside you is 10 ft away. Higher ground hides
  what lies behind it, and gives no bonus, as in the SRD.
- Climbing, jumping down, falling and flying aren't played. `make_ruling` can deal the damage of a
  fall.

A map can have 2,500 squares, and 60 on a side. One of more than 1,600 is drawn whole when the fight
starts and in `get_campaign`, and otherwise only around the creatures.

Everyone starts where the map's picture shows their letter. A fight keeps its map even when the map is
deleted later.

### The page of a fight

On the hosted server, `start_fight` and `get_campaign` end with a link for the players. The page
behind it draws the map in color and follows the fight by itself, on a phone too:

- It shows the campaign's name, the round, whose turn it is, and everyone with the letter the chat
  uses, their place, health and conditions. Heroes and allies have their Hit Points as a number, foes
  only words such as "hurt" and "Bloodied". The ground under Web, Entangle and Black Tentacles is
  marked while the caster concentrates on the spell, and a Spiritual Weapon on its square.
- A foe that no hero can see isn't there at all: one behind a wall, one that is Invisible, or any while
  the heroes are Blinded or down. What only an ally sees doesn't count. The engine decides that, as it
  does for spells.
  The assistant's replies still name every foe, so whoever plays and wants a surprise looks at the
  page and not at the list in the chat.
- Of a bigger map than 26 squares on a side, and of the open field, it shows the part around the
  creatures and spells it shows.
- A campaign keeps its link. After a fight the page says that it is over, and shows the next one when
  that starts.

**The page is private at first.** It opens only for the player whose campaign it is, after signing in
there with the account they chose when they connected Glitnir to the chat. The browser stays signed in
for 30 days, or until "Sign out" at the foot of the page. Everyone else is told that the map is private,
and nothing of the campaign, not even its name.

To let the others at the table watch, the player presses **Let anyone with the link watch** on the
page. Then everyone who has the link sees it, without an account, and a page that a friend has open
already shows the map a few seconds later. **Make it private again** takes it back as quickly. It
counts for all fights of the campaign.

Whoever watches sees what the page shows and nothing else: no Armor Class, no Hit Points of foes, no
stat blocks, secrets, rulings, campaign code or account. The link can't be used to play. It ends when
the campaign or the account is deleted.

## Places in a fight

`fight_action` takes a `cell`, column and row, for what goes to a place:

- **Moving.** The character walks there.
- **An area.** A Fireball or a Web lands on the cell, which must be in range with a clear path to it. A
  cone, a line or a cube that starts at the caster is aimed so that it covers the cell, in one of eight
  directions. An area can also be aimed at a creature in `targets`. When it would miss a creature that
  `targets` names, or the cell, nothing is cast, and the reply says what is out of its reach. A cloud
  that the engine works out nothing for, such as Silence or Fog Cloud, takes a cell and no `targets`;
  the reply gives its text to apply.
- **A teleport.** Misty Step, Dimension Door, the Goliath's Cloud's Jaunt and a Cape of the Mountebank
  move the character to the cell, if it is free, in range and, for all but Dimension Door, in sight.
  Nobody gets an Opportunity Attack. Dimension Door takes along a friend within 5 feet, named in
  `targets`.

`preview` says whom an area would catch, friends and the caster included, and spends nothing. It is
refused when the cast itself would be. The reply to the real cast names everyone too.

`spare` leaves friends out of an area that lets its caster choose, such as an Evoker's Fireball with
Sculpt Spells. `willing` names friends who choose to fail the saving throw, for a Polymorph they want.

A cast names no more creatures than the spell affects, and only of the type it is for: Hold Person at a
Wolf is refused, and nothing is spent. When someone fails a saving throw and the engine has nothing to do
with that, as with Command or Grease, the reply says so and gives the text.

These rules leave some things to the assistant. The walls, such as Wall of Fire, and Confusion are
aimed at one creature and work out what happens to that one. Any other teleport is a text to apply, such
as Teleport, the Boon of Dimensional Travel or an item's own. Monsters don't teleport. Dimension Door
into an occupied space is refused, where the SRD has the spell fail and deal damage.

A hero makes an Opportunity Attack with whatever they carry that does the most to that foe on average,
or an Unarmed Strike. The reply names the weapon. Someone with a Shield never uses a Two-Handed weapon
for it.

## Making a character

`add_character` takes everything in one call, or what the player has decided so far. Until the class,
the species, the ability scores and their method, and a name are known, the reply is the next
question with its options, and nothing is saved. The questions start with the class, the background,
the species and the scores. Then the character is saved and can play, and each reply asks one more
question: the subclass, starting equipment or gold, skills, spells, feats, Weapon Mastery. A
finished character's reply is the whole sheet. `get_campaign` shows the sheet at any time, with
everything that is still to choose. `level_up` can fill most of those gaps too.

Where the server has a suggestion, the reply names it: "The SRD recommends" for the SRD's own, and
"Suggested" for the server's, such as which scores go where and which skills. None is applied unless
the player wants it. For "you pick the rest", the reply has one call with every suggestion, and says
what has none. Above level 1 the equipment question adds what the SRD's table lets a game master give.

To correct or finish a character, `replaces` names them and only what changes is given:

- What isn't named stays: earlier choices and spells, belongings, money, the house rule. Wounds and
  spent slots and uses stay too, unless the class levels change. An item's spent charges and its
  attunement stay with the item. The dead stay dead: only `make_ruling` with `revive` brings
  somebody back (see [Rulings](#rulings)).
- `new_name` renames them, after a typo for example, and everything else stays.
- New choices and spells are added. `drop` takes some off. A Wizard's prepared spell stays in the
  book, and `spellbook:<name>` takes it out of there too.
- A pick that no longer fits, after another class or background, is taken off and named. So is one
  that a new pick replaces, when it was the only one that could make room. When several could, the
  server asks which one goes. A spell, skill or feat that the character now has without choosing it
  uses no place, and the reply says so.
- The reply names the ability scores that fell, and the skills and feats that went with a background.

To put a new hero in the place of another, give `replaces` with another `name`. That is another
person: every choice is made anew, with full Hit Points and spell slots, and attunements end. The
belongings and the money of the one before stay with them unless `equipment` or `gold` is given.
Armor they aren't trained with goes in the pack.

Starting equipment can be written as the SRD prints it: `8 javelins`, `great sword`, `20 arrows`. When
several names are wrong, the refusal lists them all.

An option can go by a short name when only one of those open to the character fits: `protector` for a
Cleric's Divine Order. When several fit or none does, the refusal gives the names that work.

What is checked:

- The six ability scores are whole numbers from 3 to 20 before increases, and come with the way they
  were made: standard array, point buy, rolled, or a house rule. The first two are proved, and a
  rolled score is 18 at most. The server doesn't roll them itself.
- Nobody has more skills, feats, styles, cantrips or prepared spells than the build gives, and class
  skills are on the class's list. Spells are of a level the class can prepare, and on its spell list.
  Those that come by themselves, from a subclass or a species for example, take no place and are always ready to cast.
- With more than one class, each one's primary ability is 13 or more.

A feature that takes spells from other lists is held to those: a Bard's Magical Secrets and Magical
Discoveries, Magic Initiate, Blessed Warrior, Druidic Warrior and a High Elf's cantrip. The Book of
Shadows takes from any. `get_srd_entry` on a class lists its spells, and on a spell names its
classes. A character from before this check keeps the spells it has. With two classes, a level
trades only spells of its own class. Arcane Vigor isn't in the SRD, and an older version offered it
by mistake: a character who had it plays on without it, and the sheet asks for another spell. An item
made to cast it stays with its owner and casts nothing until it is made anew.

Spells that come from a class, a subclass, a species or a feat are on the sheet and ready in a
fight, with the ability they are cast with. The casts that cost no slot are counted on the sheet, or
marked as at will: a Ranger's Hunter's Mark, a Paladin's Divine Smite, a Warlock's Armor of Shadows. A
Druid of the Circle of the Land picks the land, as `land:arid`, and a species with spells the ability
for them, as `lineage-ability:wisdom`.

A table can want what the rules refuse. The assistant then says the table's rule in `house_rule`. The
sheet shows it, and it stays on the campaign among the [rulings](#rulings), with what it allowed. It
stays through corrections as long as the class levels, subclass, species and background do. It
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
server keeps each option once, so a Warlock can't take Agonizing Blast, Eldritch Spear, Repelling
Blast or Lessons of the First Ones a second time, as the SRD allows.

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

Anything else in an item's description is story, and the assistant applies it. Which campaigns can
use an item, and how to change or remove one: see [Homebrew](#homebrew).

Some SRD items leave open which weapon or armor they are, such as a Flame Tongue or a +1 Weapon. They
do nothing in a fight as they are: `create_item` makes them on the weapon the player wants.

An item can hold any spell, but these fights don't cast a Reaction, a spell that takes longer than a
turn, or a few others from an item. The server says so when the item is made.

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
  It uses one when that is worth more than its attacks.
- Traits and actions of the SRD monster that it goes without, along with any that use them.

The sheet says which SRD monster it is based on, and marks each trait and action that the rules
don't play as the storyteller's. The description is the storyteller's too. The base's own attacks
keep the conditions they give; attacks and saving throw effects that the assistant makes up deal
damage and nothing else. The SRD data doesn't say how to rate a monster, so a changed one shows no
Challenge Rating, only the one its base had. The limits are about where the strongest SRD monsters
are.

A character can't take the form of one with Wild Shape or Polymorph, because the rules
choose forms by Challenge Rating.

## NPCs

`save_npc` keeps somebody the players don't play: a guard, a merchant, a companion, a villain. An
NPC has a name, a stat block from the SRD or homebrew, an attitude, a description, secrets, Hit
Points, belongings and money. A campaign keeps 30, the dead included.

- A fight has two sides, and an NPC stands on either. The server plays them, also as an ally. Six
  fight on the party's side at most, heroes and allies together. SRD monsters and homebrew can be
  allies too, and nothing of those is kept.
- Allies choose their actions as foes do, but never place a harmful breath or spell where it affects a
  hero. They can catch another ally when that is worth it.
- Nobody changes sides during a fight. Close it with `end_fight` and start it again: wounds stay.
- The party loses when nobody on its side stands. Allies use no Legendary Actions and no Legendary
  Resistance.
- Wounds stay after the fight. At 0 Hit Points an NPC dies, as monsters do. A melee attack can
  knock them out instead, and `make_ruling` with `revive` brings one back with 1 Hit Point.
- The attitude counts in checks to influence them: Advantage with a Friendly one, Disadvantage with
  a Hostile one.
- What they carry doesn't change their stat block. A potion on their list is not drunk in a fight.
- Spells of a stat block are cast in fights only. Outside one, the assistant tells the story and
  calls `change_hp`.
- When an NPC joins the party, `add_character` with `replaces` makes them a hero with a class. Their
  wounds, belongings and money come along.

The secrets are for the assistant as game master. `get_campaign` leaves them out unless it is asked
for that NPC. They are not locked: whoever opens the tool calls in the chat app can read them.

## Homebrew

Items and monsters that the assistant makes are homebrew. Lists, sheets and fights mark them, and
whatever has no mark is from the SRD. `find_items` and `find_monsters` show both, or only one of them
with `source`. A name that the SRD uses can't be taken. `search_srd` and `get_srd_entry` know only the
SRD.

Making one again under the same name corrects it. An item can't change during a fight, and a monster
not while it is in one. `remove_creation` takes one away, but not an item that a character or an NPC
has, nor a monster that an NPC uses or that is in the running fight.

Homebrew is kept on the account of the player who made it:

- All campaigns of the account can find it and use it, and nobody else sees it. It comes last in the
  lists and has the mark "another campaign", so that the assistant doesn't mix two stories unasked. A
  search by description ends with up to three of them, and they take no SRD entry's place.
- A campaign gets a copy of its own as soon as a character or an NPC has the item, an NPC uses the
  stat block or a fight begins with the monster, and the reply says so. So a change or a removal in
  one campaign never touches a character, an NPC or a fight in another one that has it already.
- Two campaigns can come to have different versions under one name. The account keeps one of them, and
  a change or a removal in the campaign with the other one leaves it alone. The reply says so.
- An assistant that makes something new under a name from another campaign is refused, and can use what
  is there, choose another name, or remove the old one first.
- An account can have 100 items and 100 monsters, and so can a campaign. While the account is full,
  what only a campaign has can still be changed there.
- Homebrew stays on the account when its campaign is deleted.

## Rulings

Sometimes the rules engine can't decide: a chandelier falls on the ogre, or a spell does something
the engine doesn't resolve. `make_ruling` then lets the assistant deal damage, heal, or start or end
a condition. It is a last resort, and it always shows:

- The server rolls the dice. The assistant can't name a number of Hit Points.
- Rulings need a reason, which the players read. The reply marks each one "not from the rules
  engine", the end of the fight lists it, and it stays on the campaign.
- A fight takes 5. Ending a condition doesn't count.
- The creature's Resistances and Immunities still apply.
- Outside a fight, rulings can only bring back a dead character or NPC, with 1 Hit Point.

The [house rules](#making-a-character) of characters are listed with them.

Rulings about an SRD rule name that rule, because a rule that needs one is a gap to fix. The makers
of Glitnir can list the rulings by rule, without campaign codes, with the reasons the assistants wrote.

## Campaigns and accounts

A player signs in with a free account, and the campaigns are there in every chat. A campaign opens
only for the account that began it. `list_campaigns` shows them, each with its code. `search_srd`,
`get_srd_entry` and `roll_dice` need no account. The server keeps nothing about a player but the
account's id, and until when a browser is signed in to the page of a fight.

An account can have 50 campaigns, each with a name of its own. A campaign holds 6 living and 20
characters in all. `delete_campaign` removes a campaign for good. The
[privacy policy](https://glitnir.tapestria.quest/privacy/) says what is kept and how to have it
deleted.

A fight that is open while Glitnir is updated may be closed by the next action, because the same
dice could then give another result. The characters keep what they had after the last one.

An update can also check a choice that wasn't checked before, and then refuse a character it
once accepted. `get_campaign` names the character, says why and shows what is saved, so that the
assistant can repair it with `add_character`. The other characters can play on. The same goes for a
homebrew item or monster whose base the SRD no longer has: `get_campaign` names it, and it works again
once it is made anew.

## What isn't covered

- Steady Aim, Reckless Attack, Frenzy, Brutal Strike, Sacred Weapon, Quickened Spell, Patient Defense,
  Step of the Wind and Stunning Strike. A fight refuses them before anything is spent.
- Moving or using a Bonus Action after the action, when that is a cast, a Dodge, a Help or a character's
  only attack: it ends the turn. The SRD sets no such order. The turn goes on after an Attack action
  with several attacks, and after a hit that a spell such as Divine Smite can follow.
- The action that Hide takes. Only a Rogue's Cunning Action pays for it, with the Bonus Action.
- How big a creature is that someone grapples, shoves or pushes with a weapon's Push, and the free hand
  that a Grapple needs. The SRD's limit is one size larger than the attacker, and Large for Push.
- How far Etherealness and Pass without Trace reach, and at what level Etherealness takes others along.
  Holy Aura is played for one creature.
- The Boon of Irresistible Offense, whose damage ignores Resistance.
- How many arrows or thrown weapons are left. A javelin on the sheet can be thrown again and again.
- Care for oneself among allies that the server plays: a Commoner with 1 Hit Point left still attacks.
- All rays of a spell are aimed at once: those left over when their target falls are lost.
- Ready actions, moving a Hunter's Mark, and Reactions other than [Shield and
  Counterspell](#reactions): Feather Fall, Uncanny Dodge, the Reactions of monsters. A cast that would
  only waste its slot is refused.
- What a monster does besides damage where its text isn't a plain condition. The reply [quotes
  it](#what-a-hit-does-besides-damage). Traits that act by themselves, such as the Ghast's Stench,
  aren't quoted: `find_monsters` shows them.
- What a spell does on later turns, such as Call Lightning's next bolts, a Moonbeam that moves on or a
  wall's damage to who enters it, and the explosion of an Ice Knife. The reply says so when the spell is cast. A Spiritual
  Weapon does attack again.
- True Strike, Sorcerous Burst, Delayed Blast Fireball and Phantasmal Killer. A fight refuses them
  before a slot is spent.
- What a spell does outside a fight. `cast_or_use` spends the slot and gives the text, and
  the assistant applies it. Mage Armor cast before a fight doesn't count in it.
- A Monk's Self-Restoration, which ends Charmed, Frightened or Poisoned at the end of the monk's turn.
  The assistant ends it with [`make_ruling`](#rulings).
- Features that let a class cast more, such as Arcane Recovery, Magical Cunning and Natural Recovery.
- Damage in a fight that no creature deals, such as a falling tree, other than by
  [rulings](#rulings).
- Temporary Hit Points and lasting effects don't carry from one fight to the next.
- Changing prepared spells, weapon masteries or Wild Shape forms after a Long Rest, other than with
  `add_character`, `replaces` and `drop`.
- Experience points, and homebrew spells and classes.
- Light, doors that open or close, climbing, falling and flying aren't part of fights, on any map.
- About 65 spell effects, such as Vicious Mockery's Disadvantage, some of what others change, such
  as Haste's additional action, and the spells and items the engine doesn't resolve. They are
  accepted, and the reply gives their text for the assistant to apply. The
  [capability matrix](https://doomring.tapestria.quest/capabilities/) lists what resolves.

## Development

Notes for working on the code. In a checkout of the repository:

```bash
uv sync --extra dev
make check                                        # in packages/glitnir-mcp
uv run --package glitnir-mcp glitnir-mcp          # over stdio, without accounts
uv run --package glitnir-mcp glitnir-mcp --http   # at http://127.0.0.1:8030/mcp
uv run --package glitnir-mcp glitnir-mcp --help   # all options
```

`tests/test_every_monster.py` fights every SRD monster and takes about two minutes. Leave
it out with `--ignore tests/test_every_monster.py` while you work.

`entry_vectors.npz` holds what a larger model made of each SRD entry, for the search by meaning.
When an entry's text changes, a test fails and names it. Then run `make vectors`, which encodes the
changed entries again. The first time it downloads that model, 436 MB.

### Search model

```bash
uv run --package glitnir-mcp --extra meaning glitnir-mcp --fetch-model   # once
uv run --package glitnir-mcp --extra meaning glitnir-mcp
```

- The tests of what the model finds are skipped until it is in its usual folder. CI fetches it.
- The `meaning` extra adds about 150 MB of libraries. The model is a 24 MB download, and takes
  about 100 MB of memory and a second at the start.
- `--fetch-model` downloads one fixed revision from Hugging Face and checks each file against its
  known SHA-256. Run again, it fetches only what is missing or damaged. The server itself never
  downloads anything.
- The first lines of the log say how the search goes. Without the model, or with a broken one, the
  server starts all the same, goes by words and says why.
- Homebrew is read at the first search that goes by meaning, and again after a restart: about a
  tenth of a second for a monster. Other calls go on meanwhile.

### Saved data

- Without accounts, whoever has a campaign's code can play it. The database keeps a hash of the
  code, never the code, so a lost code can't be recovered. Homebrew belongs to one campaign.
- A fight is saved as its starting point, a dice seed and the actions taken. The server also keeps
  the fights played last in memory, up to 16 MB, and goes on from there. A fight that isn't there is
  played from its start, so it survives a restart, but not an update of the server, the engine or
  the dataset.
- An older version opens campaigns that a newer one saved, but its first save of a campaign drops
  what it doesn't know, such as NPCs. One from before homebrew was kept on accounts
  shows each campaign only its own, and its `--export-account` and `--delete-account` leave out what
  is on the account: run them again with the newer version. Homebrew that a player removes while the
  older version runs is still on the account when the newer one is back. So copy the data folder
  before switching versions.
- The page of a campaign's fights has a random code of its own, which the database keeps as it is,
  with whether the page is shared. `--export-account` prints both. A campaign gets the code with its
  first fight on a server with `--pages-client-id`. Without its campaign there is no page.
- A browser that signed in on a page has a random value in a cookie. The database keeps the hash of it,
  the account's id and when it ends, 30 days later. An account has 20 of these at most, and a new one
  ends the oldest. Those that have ended are removed at the next sign-in of anybody.
  `--export-account` lists them, and `--delete-account` removes them. A version from before the pages
  knows nothing of them: run its `--delete-account` again with the newer one.
- `--rulings` lists all rulings by SRD rule.
- `--export CODE` prints everything kept about a campaign as JSON, and `--delete CODE` removes it
  for good, also while the server is running. Both refuse a campaign that has an owner. Copies of
  the database still have it.
- `--export-account ID` and `--delete-account ID` do the same for everything an account has. An app
  that is signed in can begin a new campaign until its token runs out, so run `--delete-account`
  once more after that.

### HTTP

- The server listens without HTTPS. `--public-host` names the host it is reached by, and a request
  for any other name is refused.
- The limits on calls and new campaigns are counted in memory by one process. `--calls-per-minute`
  doesn't count `search_srd`, `get_srd_entry` and `roll_dice`.
- The calls about fights run one after the other for all players, while dice and checks outside
  fights go on. So an account has 5 such calls under way at most, and further ones are refused
  until a reply has come.
- The log has one line for each call, with the tool, the outcome, the time and part of the
  campaign's hash. It never has the code or what was said. A call with arguments that the tool
  doesn't take, such as a name that is too long, is turned away before that: it isn't counted or
  logged.

`--pages-client-id` turns on the pages of fights. They are below `/f/` on the host of
`--public-url`, so anything in front of the server must pass that path on. Without the option there
are no pages and no links, and what is below `/f/` doesn't exist. It needs [sign-in](#accounts),
because a page opens at first only for the account that keeps the campaign. Whoever hosts the server
registers a client for it at their sign-in service:

- a public client, without a secret, for the authorization code flow with PKCE (`S256`)
- the scope `openid`
- the redirect address `<public host>/f/signed-in`, such as `https://rules.example.com/f/signed-in`

The id of that client is the option's value. The service must say where its addresses are at
`/.well-known/openid-configuration` and sign its ID tokens with RS256.

- The browser is sent to the service and comes back with a code, which the server trades for an ID token.
  It takes the account's id from that and drops all tokens. It asks without a `resource`, so the
  access token that comes along opens nothing at `/mcp`. The service isn't told which page it is for.
- Whether a browser may see a page is decided anew for every request. A private page answers 403 with
  the same text for every campaign.
- The two cookies, one for ten minutes from the start of a sign-in and one for the 30 days after it, are
  `HttpOnly` and `SameSite=Lax`, and on an https address `Secure` with the prefix `__Host-`. The
  buttons work only from the page itself.
- Whoever is signed in to an account that doesn't have the campaign can sign in with another one: the
  server then sends `prompt=login` along, so that the service asks again who it is.
- Signing in has limits of its own: 30 codes a minute are traded for one page and 300 for all together.
  Whoever is signed in or watches notices nothing of them. Somebody with the link who sends made-up
  codes can use them up, and nobody can sign in for that page until they stop. The server waits 5
  seconds at most for each answer of the service. Only others who sign in may wait meanwhile, not
  whoever plays or watches.
- Looking changes nothing. A page takes the fight as it was saved last, from the copy in memory or
  else from its start, in a thread beside the tools' calls, and never changes the campaign or that
  copy.
- One drawing is made for each saved change, however many people watch, and the drawings used last
  stay in memory, up to 8 MB. An open page asks every 3 seconds whether there is anything new, down to
  every 10 when nothing happens for a while, and not at all in a tab that nobody looks at. While there
  is nothing new, the answer is an empty 304 that reads only the campaign's version and who may look.
- Each page answers 6,000 requests a minute, which is 300 viewers, and all together 20,000, apart from
  the limits on calls. The requests of a page's owner are counted by themselves, so that no crowd keeps
  the owner from making it private. So are those for pages that don't exist, up to 2,000: whoever tries
  out codes closes no page.
- Pages load their script and their style from the same host and nothing from anywhere else. Search
  engines are told to leave them out, the address isn't sent on to other sites, and nothing on the
  way may store them.

### Accounts

`--sign-in-issuer` names the OAuth service that keeps the accounts, written exactly as the `iss` of
its tokens, and `--public-url` the full address that players connect to. Only the two together work.
The server only checks tokens and holds no secret of that service. For the pages of fights it is
also [a client of it](#http).

- A call without an account to any tool but `search_srd`, `get_srd_entry` and `roll_dice` gets a 401
  that says where to sign in, as the
  [MCP authorization specification](https://modelcontextprotocol.io/specification/latest/basic/authorization)
  describes. The app finds the details at `/.well-known/oauth-protected-resource/mcp`, so anything
  in front of the server must pass that address on too.
- Access tokens have the form of [RFC 9068](https://www.rfc-editor.org/rfc/rfc9068), signed with
  RS256 and of the type `at+jwt`. The service publishes its keys at `/.well-known/jwks.json` under
  its address. The audience (`aud`) must be the `--public-url`. The server asks for one permission,
  `openid`, and keeps the account's id (`sub`). It also keeps each campaign's code, because
  `list_campaigns` shows it. The code opens nothing by itself.
- Campaigns that began without accounts stay in the database, but open only on a server without
  sign-in, and one that has an owner never opens there.
- The first start of a version that keeps homebrew on accounts puts the homebrew of each campaign on
  its owner's account. Where two campaigns use one name for different things, the account gets the
  one played last. Of more than 100 items or monsters it gets the newest 100. Each campaign keeps its
  own.

The options that lower an account's limits are off by default:

- `--campaigns-per-account` and `--living-per-campaign` stop only a new campaign and a new character.
  Nothing that is there is deleted or locked: an account with more than its limit plays on in all of
  it, and a character can still be corrected or replaced (`replaces`) and a dead one brought back, up
  to 6 living. Dead characters don't count.
- `--unlimited-accounts` is a UTF-8 text file with one account id (`sub`) a line. Blank lines and
  lines that begin with `#` don't count. The file is read anew each time, so a change counts from the
  next call: write a new file and rename it into place. If it can't be read, nobody is limited and a
  warning is logged.
- A refusal names the `--limits-page`, and with it gives the last 6 characters of the account's id,
  so that a player can tell which account a chat uses.

## License

The code is MIT. The rules text comes from [`dnd5e-srd-data`](https://pypi.org/project/dnd5e-srd-data/),
which is licensed CC-BY-4.0 from the System Reference Document 5.2 and 5.2.1 by Wizards of the
Coast LLC, and so are the entry vectors made from it. The search model, MongoDB's
[mdbr-leaf-ir](https://huggingface.co/MongoDB/mdbr-leaf-ir), is under Apache-2.0 and isn't part
of this package: see [LICENSES.md](https://github.com/tapestria/doomring/blob/main/LICENSES.md). Not
affiliated with or endorsed by Wizards of the Coast.

---

Glitnir and Doomring are free to use. Both come from [Tapestria](https://tapestria.quest), a
persistent AI RPG by a solo developer.
