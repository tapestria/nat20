# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.14.0]

A fight now has a page of its own: the map in color, who stands where and how they are doing, live.
It is private until the player lets everyone at the table watch. And there are twelve more maps to
fight on, nine of them with ground at different heights.

A fight that is open during the update is closed once, because it can't be played on by other rules.
The characters keep the Hit Points, spell slots and items they had after the last action.

### Added

- A page that shows a campaign's fights and follows them by itself, on a phone too. `start_fight` and
  `get_campaign` end with its link, on a server with `--pages-client-id`. It draws the map with walls,
  steps, heights, rough ground and the ground under Web, Entangle and Black Tentacles, and lists
  everyone with their health and conditions. A foe that no hero can see isn't shown. The page ends
  when the campaign or the account is deleted.
- The page is private at first: it opens only for the player whose campaign it is, who signs in there
  with the account they chose when they connected Glitnir to the chat. A button on it lets everyone
  with the link watch, without an account, and another makes it private again. Pages that are open
  follow a few seconds later.
- `--pages-client-id` turns the pages on. It names a public client at the sign-in service, and the
  README says how to register one. Without it there are no pages and no links.
- Twelve maps: `crypt`, `castle-courtyard`, `ship-deck`, `gorge-bridge`, `mine`, `swamp`, `rooftops`,
  `sewer`, `arena`, `throne-room`, `tower-stairs` and `hilltop-ruin`. Nine of them have ground at
  different heights, such as a wall for archers or a stair to hold.
- A fight on the open field names the other maps, for a scene that has a place.

### Changed

- The drawing of a map with heights counts them from the lowest bare ground, which is `.`, and no
  longer from the ground of the map.

### Fixed

- The Invisible Stalker, and homebrew made from it, has the Invisible condition from the start of a
  fight: attacks on it have Disadvantage and its own have Advantage. `make_ruling` can end the
  condition.

## [0.13.0]

Two things stand out. A long fight answers nearly as quickly as a short one. And whoever a spell holds
gets free as the spell's text says: with an action against Web or Entangle, with a companion's help
from Sleep, with a saving throw where the spell asks for one.

A fight that is open during the update is closed once, because it can't be played on by other rules.
The characters keep the Hit Points, spell slots and items they had after the last action.

It runs on `dnd5e-engine`, `dnd5e-srd-data` and `nat20-bridge` 0.12.0, whose changelogs have the rest.

### Added

- A character held by a spell can get free: `escape_grapple` in `fight_action` makes the check against
  Web, Entangle, Black Tentacles and the others with one. The turn says what holds the character, the
  check and the DC, and a refused move says what to do first.
- `help` wakes a companion from Sleep, Eyebite or Hypnotic Pattern, and the turn says when somebody
  needs it.
- Monsters and allies held by a spell try to get free when they can harm nobody.

### Changed

- A long fight answers nearly as quickly as a short one. The server keeps the fights played last in
  memory, up to 16 MB, and goes on from there instead of playing the whole fight again at every call.
  After a restart the first call plays the fight from its start once, as before.

### Fixed

- Spells ask for another saving throw when their text says so: Web and Entangle no longer let go by
  themselves at the end of a turn, Blindness/Deafness can now be shaken off, and Dominate Person's
  target saves when it takes damage.
- Damage from the caster's side ends Suggestion, Charm Person and the like on its target, and Stinking
  Cloud poisons for one turn. The reply says what the cloud does on later turns.
- After a Reaction spell on the character's own turn, such as Hellish Rebuke, the turn goes on.
- Hypnotic Pattern and Resilient Sphere take Concentration.
- Sneak Attack counts whenever the attack roll has Advantage, such as against a Restrained or Prone
  target, and no longer counts with Disadvantage. With Vex it counts once a turn. Trying to use it as
  an action tells the whole rule.
- A creature with both Resistance and Vulnerability to a type of damage takes the right amount: halved
  first, then doubled.
- The check to break or escape a rope, manacles and the like tells why it had Disadvantage.
- The memory of the server no longer grows with every call about a fight: the engine kept the last 64
  fights it had played.

## [0.12.0]

Four things stand out. A campaign keeps the people the players don't play, and they fight on either
side. The assistant can draw a battle map for a scene, with towers and canals too, and start a fight
on it. A character can be made one question at a time, and corrected by saying only what changes. And
monsters no longer stand idle: they fight whoever bars the way, so holding a door or a corridor is
harder now.

A fight that is open during the update is closed once, because it can't be played on by other rules.
The characters keep the Hit Points, spell slots and items they had after the last action.

It runs on `dnd5e-engine`, `dnd5e-srd-data` and `nat20-bridge` 0.11.0, whose changelogs have the rest.

### Added

**NPCs**

- `save_npc` keeps somebody outside the party: a guard, a merchant, a companion, a villain. An NPC has
  a stat block, an attitude, a description, secrets for the game master, wounds, belongings and money.
  `get_campaign` lists them, and shows one in full with `npc`.
- `start_fight` takes NPCs as foes, and `allies` that the server plays at the party's side. An ally
  never places a harmful breath or spell where it affects a hero. The party loses only when nobody on
  its side stands.
- `make_check`, `change_hp`, `change_inventory`, `take_rest` and `make_ruling`'s `revive` work for NPCs. A
  Friendly or Hostile NPC gives Advantage or Disadvantage on checks to influence them.
- `add_character` with `replaces` lets an NPC join the party, with their wounds, belongings and money.

**Battle maps**

- `make_map` draws a map from a setting or a description, with a picture, a code and a link.
  `change_map` changes it, `get_map` shows it again, and `save_map`, `find_maps` and `delete_map` keep
  a library. They need an account. No map is saved under the name of a built-in one.
  They need a map server, which the hosted service doesn't have yet.
- `start_fight` takes the code or link of such a map. Everyone starts where the picture shows their
  letter, and the fight keeps the map even when it is deleted.
- Fights draw thin walls between two cells, and low cover that stands on rough ground.
- Such a map can have ground at different heights, joined by steps. The drawing shows both, distances
  count the height, higher ground hides what lies behind it, and foes and allies come round by the
  steps. A move that an edge stops is told where the steps are. Climbing, falling and flying aren't
  played. The built-in maps are level, as before.
- Such a map can have up to 2,500 squares, and 60 on a side. A big one is drawn whole at the start and in
  `get_campaign`, and otherwise around the creatures only.

**Characters question by question**

- `add_character` can be called with what is known so far. Until the character can be saved, the
  reply is the next question with its options. After that, an unfinished character's reply asks one
  question, with a suggestion where there is one and one call that takes every suggestion. Each of
  these replies names what is still open after the question.
- `drop` in `add_character` takes choices and spells off a character, and `new_name` renames one.

**For developers**

- `--maps-url` names a map server, whose tools are offered beside this server's. It is off by default
  and needs `--sign-in-issuer`. The tools of this server never wait for it. A list of tools or an
  answer of its that an app couldn't take is left out, and an account has 5 calls to it at once.

### Changed

**In fights**

- Monsters fight whoever they can get at. One used to do nothing beside a fighter in the only door
  while a weaker hero stood behind it, and a legendary action was lost when the weakest hero was out
  of its reach. Whoever holds a door or a corridor now takes the blows of all who come through it. A
  grappled monster that can harm nobody tries to escape.
- Divine Smite, Searing Smite, Shining Smite and Ensnaring Strike are cast right after a hit, on the
  creature hit, and are refused otherwise. They used to deal their damage without one. A Critical Hit
  doubles their dice.
- Grapple and Shove take one attack of the Attack action, and no longer end the turn at once.
- A ranged attack with a spell has Disadvantage next to a foe, as one with a bow has. So have the ranged
  attacks of foes and allies, and one that throws or shoots next to a hero stays there.
- The dying can be stabilized: with Spare the Dying, a Healer's Kit, or `help` and a Medicine check.
- Moonbeam, Cloudkill, Flaming Sphere, Guardian of Faith, Vampiric Touch and other lasting spells say
  what they go on doing and the rules engine doesn't play.
- The reply says which foes are fleeing, and when `end_fight` fits. It says how many Unarmed Strikes of
  Flurry of Blows are open, and tells a lost concentration once.
- A move may lead over a creature that can't act, such as a sleeping foe, as over rough ground.
- A fight tells why a number is what it is: "misses (Disadvantage: Dodge)", "takes 4 fire damage
  (Resistance)". It does so for heroes and foes, and says when Advantage and Disadvantage cancel out.
- A long fight holds up nobody else's dice. Each action plays the fight again from its start, which now
  happens beside the other calls. An account has 5 such calls under way at most.
- A fight that had to be closed names the foes it began against.
- A new creature in a fight skips the number that would give it the name of a character or an NPC.
- When more than 12,000 characters happen in a fight before a player can act, as when allies fight on
  after the last hero falls, the reply leaves out the middle and says so.

**Correcting a character**

- `replaces` keeps what isn't given. New choices and spells are added to the old ones, and picks that
  no longer fit are taken off and named. Before, everything had to be given again.
- A correction with `replaces` no longer heals: wounds and spent slots and uses stay unless the class
  levels change. Spent charges of items and rolled Hit Points stay in any case. A house rule stays
  as long as what it was made for does.
- A dead character who is corrected with `replaces` stays dead, and the reply says so. Before, they
  came back to life. Only `make_ruling` with `revive` does that.
- `replaces` with another `name` puts another person in a character's place. They begin with choices of
  their own and at full strength, and have the belongings and the money of the one before, unless
  `equipment` or `gold` is given. Attunements end. A part of the name, such as the first name, still
  means the same character.
- A correction names what else the character has less of: ability scores that fell, and the skills and
  feats that went with a background. A pick that the new background gives by itself is named as such.
- The reply of `add_character` is the whole sheet only for a finished character. On a server without
  accounts, it ends with the campaign's code, as that is the player's only way back.

**Tools**

- The toolkit is now called "Glitnir: RPG Tools". Its rules are still those of the fifth edition. The
  package, its commands and its tools keep their names.
- `remove_item` and `remove_monster` are one tool, `remove_creation`, which removes NPCs too. An app
  that still calls the old ones is told, and so is one that gives the wrong kind.
- The list of tools no longer says "or null" of each argument that can be left out, so it is shorter.
  A null is still accepted.

### Fixed

- Resistance to Bludgeoning, Piercing or Slashing damage holds against magic weapons and spells. A magic
  mace used to get past a Treant's.
- A spell on several creatures reaches everyone named: Aid, Mass Healing Word, Fly, Water Breathing and
  others affected only the first. Mass Heal, Beacon of Hope, Seeming and Jump with a higher slot no
  longer refuse them. Chain Lightning leaps to three more.
- Confusion, Wall of Fire, Wall of Thorns, Wind Wall and Blade Barrier are played for one creature, and
  say so when several are named. They left the others out without a word.
- Spirit Guardians reaches 15 feet and Vampiric Touch 5, for heroes, allies and foes. Both reached
  across the map. Vampiric Touch heals its caster.
- Whoever sees somebody past a wall's corner is seen by them too.
- A spell on oneself, such as Mirror Image, takes nobody else's name.
- A refusal says "no clear line to it" when a wall is the reason, not "out of range", and how far away
  the target is when the distance is.
- A class feature that fights don't play, such as Steady Aim or Reckless Attack, is refused in plain
  words, and no longer sent to `make_ruling`. A Paladin's Channel Divinity no longer offers a Cleric's
  options.
- `change_hp` takes its amount as a number too: 7 as well as "7".
- `roll_dice` refuses "4d6kh3 4d6kh3" as several rolls. It quoted another number of dice.
- When an NPC with secrets joins the party, the reply says that the secrets are deleted.
- A fight writes names as the rules do: "Shield of Faith" and "Hunter's Mark", not "Shield Of Faith"
  and "Hunters Mark". A list that is cut short says "1 more matches".
- One rule for finding a creature by its name, in every tool: the full name first, then the start of
  one, such as "Brenna" for Brenna Ironvow, then any of its words. A tool refuses only when that fits
  two, and names them. `make_check`, `fight_action`'s `character`, `start_fight`'s NPCs and
  `get_campaign` took the full name alone. In a fight whoever still stands comes before the fallen, and
  a stat block's name before a part of an NPC's.
- What can't be undone takes an NPC's full name: `save_npc`, `remove_creation` and `add_character`'s
  `replaces`.
- When `spare` is refused, the reply says what is missing: an Evoker gets Sculpt Spells at level 6, and
  it helps with Evocation spells alone.
- A magic weapon whose entry leaves open which weapon it is, such as a Vorpal Sword, says in a list
  which base weapons there are to choose from. It said "Simple melee; damage none".
- `find_items` lists the campaign's own homebrew that has every word asked for, and knows a homebrew
  weapon by its base: "magic sword" finds a magic longsword of your own among the SRD's. The entry of
  an SRD item or monster names such homebrew too, and a list says how much of it was left out.
- What lasts "until the start of your next turn", such as Ray of Frost's slower Speed, ends as that turn
  starts. It ended with that turn. What a Hammer of Thunderbolts, a Mace of Disruption and a Staff of
  Thunder and Lightning do until the end of your next turn no longer ends too early.

## [0.11.0]

Three things stand out. Monsters use their whole stat blocks, so fights are harder. A player with
Shield or Counterspell ready is asked at the moment it matters. And homebrew items and monsters
follow a player's account into every campaign.

A fight that is open during the update is closed once, because it can't be played on by other rules.
The characters keep the Hit Points, spell slots and items they had after the last action.

It runs on `dnd5e-engine`, `dnd5e-srd-data` and `nat20-bridge` 0.10.0, whose changelogs have the rest.

### Added

**In fights**

- When Shield or Counterspell can answer an attack or a spell, the fight stops, says what happens and
  waits: `fight_action` with `react` or `no_reaction` goes on.
- A monster's hits do what its text says: a Wolf's Bite knocks Prone, a Crocodile's holds, a Ghoul's
  Claw paralyzes. The reply quotes what stays with the game master, such as a charge or being swallowed.
- `fight_action` takes a `cell`, for a teleport such as Misty Step or the point where a Fireball lands.
  `preview` says whom an area would catch and spends nothing.
- `spare` leaves friends out of an area, as an Evoker's Sculpt Spells does, and `willing` names friends
  who choose to fail a saving throw, for a Polymorph they want.
- A fight opens with the Initiative order and says who was surprised. A character at 0 Hit Points is
  shown as dying, with the Death Saving Throws so far, or as stable.
- A Life Domain Cleric's Disciple of Life and Blessed Healer count, in a fight and outside it.

**Outside fights**

- `make_check` rolls for monsters too, for several creatures at once, and against another creature: its
  Passive Perception, spell save DC, a grapple, an attempt to influence it or a roll of its own. `bonus`
  adds dice such as Guidance's 1d4.
- `search_srd` and `get_srd_entry` find the rules themselves: cover, falling, grappling, travel pace.
- With accounts, homebrew items and monsters are kept on the account and work in all its campaigns.
  `remove_item` is new.
- A class lists its spells, and a spell names its classes.
- The Werewolf, the Giant Centipede, the Giant Wasp and the Monk's Self-Restoration. The entry of a
  creature that can change its form says which one a fight plays.

**For developers**

- `--campaigns-per-account` and `--living-per-campaign` limit what an account keeps,
  `--unlimited-accounts` lets some accounts off, and `--limits-page` names a page about it. All are off
  by default.

### Changed

- Fights are harder. A monster takes the act worth most by the numbers of its stat block: its whole
  Multiattack, a breath, a spell, a bow from afar. In our test fights parties lost 63% of their Hit
  Points where it was 58%, with most of the difference above Challenge Rating 5.
- The toolkit is called "Glitnir: 5e Game Master Tools", and the rules engine it is built on is Doomring.
  The package, its commands and its tools keep their names.
- An argument a tool doesn't have is refused by name, with the ones it has. It was ignored, and the
  call did something else than was asked.
- When a monster's target falls, the rest of its Multiattack goes to another standing enemy within
  reach, or isn't made. The SRD leaves that choice to the game master.
- Monsters roll Initiative with the bonus their stat block prints.
- `make_ruling` refuses to bring a dead character back while six others in the campaign are alive.
- `create_item` refuses the names of starting equipment, such as "Javelins", as it does the SRD's
  other names.
- The tools' descriptions say what each tool does and when it applies, in fewer words, and give the
  assistant no orders. `make_ruling` has a new title. The tools that change nothing when the same call
  comes again say so in their annotations.
- Replies use no dashes: "Hedda attacks Bandit 1: rolls 18, hits."
- A character's spells must be on the spell list of the class that prepares them, unless the table has a
  house rule for it. One made before this check keeps the spells it has.
- A cast at a creature of the wrong type, or at more creatures than the spell affects, is refused before
  the slot is spent.
- An item that casts a Reaction or a spell with a long casting time is refused in a fight and keeps its
  charge.
- Checks count class features, magic items and auras, such as Danger Sense, a Cloak of Elvenkind or a
  Paladin's Aura of Protection.

### Removed

- Arcane Vigor, which isn't in the SRD 5.2. A character who had it plays on without it, and the sheet
  asks for another spell. An item made to cast it casts nothing until it is made anew.

### Fixed

- Striking a creature that is dead already is refused, and costs nothing. It took the turn.
- Entries have the SRD's own words. Hints for another app are gone, attacks show their reach and
  range and stat blocks their Initiative, and about 100 stat blocks have
  the numbers, damage types and immunities that the SRD prints. Ice Knife is there; its explosion is
  left to the game master.
- Refusals are in plain words and say what to do next. When several names on a character are wrong, one
  reply lists them all.
- Names work as the SRD prints them: "8 javelins", "great sword", "high elf". A short name will do for
  an option when only one fits: "protector".
- A hit with a penalty never heals its target.
- A spell that does more than the rules here work out, such as Guiding Bolt's Advantage, says which
  part is done and which is left to tell.
- An attack that misses by cover says so.
- An old homebrew monster that shares its name with a stat block new to the SRD's list stays the
  campaign's own.
- A first name is enough for a character when only one has it.
- Healing says how many Hit Points really came back.
- A failed save with an effect that the rules here don't work out, as with Command or Grease, is told,
  with the text to apply.
- An Opportunity Attack uses the best weapon at hand and names it.
- "Move to" a creature finds every square the attack works from, takes the quickest way past rough
  ground, and isn't fooled by a thin wall. The list below the map says who stands on rough ground.
