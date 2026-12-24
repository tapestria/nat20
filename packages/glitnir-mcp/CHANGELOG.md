# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
