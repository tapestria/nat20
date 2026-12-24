"""The rules reference: finding SRD 5.2 entries and writing them out."""

from __future__ import annotations

import difflib
import re
import unicodedata
from collections.abc import Callable, Collection, Iterable, Mapping
from contextvars import ContextVar
from functools import lru_cache
from types import MappingProxyType
from typing import Any, Literal, get_args

from dnd5e_engine import configure_lib_loader
from dnd5e_srd_data import BundledAssetLoader
from dnd5e_srd_data.schema.item import Item
from dnd5e_srd_data.schema.monster import Monster
from nat20_bridge.encounter import sanitize_name
from nat20_bridge.models import ABILITY_ALIASES
from pydantic import BaseModel

from glitnir_mcp.errors import GameError
from glitnir_mcp.prose import Speaker, plain, signed

Category = Literal[
    "spells",
    "monsters",
    "items",
    "conditions",
    "classes",
    "subclasses",
    "species",
    "backgrounds",
    "feats",
    "features",
]
CATEGORIES: tuple[Category, ...] = get_args(Category)
SOURCE = "Source: System Reference Document 5.2, Wizards of the Coast LLC, CC-BY-4.0."

HOMEBREW = "Homebrew: made for this campaign, not from the SRD."

_FRACTIONS = {0.125: "1/8", 0.25: "1/4", 0.5: "1/2"}
_SCHOOLS = {
    "abj": "Abjuration",
    "con": "Conjuration",
    "div": "Divination",
    "enc": "Enchantment",
    "evo": "Evocation",
    "ill": "Illusion",
    "nec": "Necromancy",
    "trs": "Transmutation",
}


# What the SRD's starting equipment calls things that the dataset names otherwise.
_ALSO_CALLED = {
    "arcane focus": "arcane focus varies",
    "druidic focus": "druidic focus varies",
    "holy symbol": "holy symbol varies",
    "spellbook": "book",
    "travelers clothes": "clothes travelers",
}

_CRAFTS = (
    "carpenter cartographer cobbler glassblower jeweler leatherworker mason potter smith tinker "
    "weaver woodcarver"
)
# What the starting equipment leaves to the player, by the kind of tool.
_KINDS_OF_TOOLS = {
    "artisans tool": (
        *(f"{name}s-supplies" for name in ("alchemist", "brewer", "calligrapher", "painter")),
        *(f"{name}s-tools" for name in _CRAFTS.split()),
    ),
    "gaming set": ("dice", "dragonchess"),
    "musical instrument": ("flute", "lyre", "pan-flute"),
}

_MARK_RE = re.compile(r"(?:\s*\(homebrew\))+\s*$", re.IGNORECASE)

# The made-up items and monsters of the campaign this call is about. The engine
# reads both through one loader for the whole process, and a server plays many
# campaigns at once, each call in a context of its own.
_OWN_ITEMS: ContextVar[Mapping[str, Item]] = ContextVar("own_items", default=MappingProxyType({}))
_OWN_MONSTERS: ContextVar[Mapping[str, Monster]] = ContextVar(
    "own_monsters", default=MappingProxyType({})
)


def use_items(items: Iterable[Item]) -> None:
    """Make these the campaign's own items for the rest of this call."""
    _OWN_ITEMS.set({item.slug: item for item in items})


def own_items() -> Mapping[str, Item]:
    return _OWN_ITEMS.get()


def use_monsters(monsters: Iterable[Monster]) -> None:
    """Make these the campaign's own monsters for the rest of this call."""
    _OWN_MONSTERS.set({monster.slug: monster for monster in monsters})


def own_monsters() -> Mapping[str, Monster]:
    return _OWN_MONSTERS.get()


def _own(category: Category) -> Mapping[str, Item] | Mapping[str, Monster]:
    if category == "items":
        return own_items()
    return own_monsters() if category == "monsters" else {}


def is_own(category: Category, slug: str) -> bool:
    return slug in _own(category)


def marked(item: str) -> str:
    """An item's slug, with a mark on one that isn't from the SRD."""
    return f"{item} (homebrew)" if is_own("items", item) else item


def clean_name(name: str, max_len: int = 80) -> str:
    """Words for an entry of the campaign's own: on one line, and free of the
    brackets that are markup in the rules data and of the homebrew mark."""
    return unmarked(sanitize_name(re.sub(r"[\[\]{}]", "", name), max_len))


def unmarked(name: str) -> str:
    """``name`` without the mark, for a reader who copied it along."""
    return _MARK_RE.sub("", name)


class _Library(BundledAssetLoader):
    """The bundled SRD, each entry read from disk once. Replaying a fight asks
    for the same few entries hundreds of times. A campaign's own items and monsters
    join it."""

    def __init__(self) -> None:
        super().__init__()
        for getter in (
            "get_spell",
            "get_spell_by_uuid",
            "get_species",
            "get_class",
            "get_subclass",
            "get_background",
            "get_feat",
            "get_feature",
            "get_condition",
        ):
            setattr(self, getter, lru_cache(maxsize=None)(getattr(self, getter)))
        self._srd_item = lru_cache(maxsize=None)(super().get_item)
        self._srd_monster = lru_cache(maxsize=None)(super().get_monster)

    def get_item(self, slug: str) -> Any:
        return own_items().get(slug) or self._srd_item(slug)

    def get_monster(self, slug: str) -> Monster | None:
        return own_monsters().get(slug) or self._srd_monster(slug)


@lru_cache(maxsize=1)
def library() -> BundledAssetLoader:
    """The SRD, which the engine reads too from the first call on."""
    loader = _Library()
    configure_lib_loader(loader)
    return loader


def lookup(category: Category, slug: str) -> Any:
    """The entry, or ``None``."""
    loader = library()
    getters: dict[Category, Callable[[str], Any]] = {
        "spells": loader.get_spell,
        "monsters": loader.get_monster,
        "items": loader.get_item,
        "conditions": loader.get_condition,
        "classes": loader.get_class,
        "subclasses": loader.get_subclass,
        "species": loader.get_species,
        "backgrounds": loader.get_background,
        "feats": loader.get_feat,
        "features": loader.get_feature,
    }
    return getters[category](slug)


@lru_cache(maxsize=1)
def index() -> tuple[tuple[Category, str, str], ...]:
    """Every entry as ``(category, slug, name)``."""
    return tuple(
        (category, slug, lookup(category, slug).name)
        for category in CATEGORIES
        for slug in library().list_slugs(category)
    )


def key(text: str) -> str:
    """Letters of any script, digits and single spaces: "Mage's Armor" and
    "mages-armor" meet."""
    text = unicodedata.normalize("NFKC", re.sub(r"['\u2019]", "", text.casefold()))
    return " ".join(re.sub(r"[^\w ]|_", lambda m: m[0] if _is_mark(m[0]) else " ", text).split())


def without_marks(text: str) -> str:
    """``text`` without the accents and vowel signs that are characters of their
    own, which ``\\w`` leaves out."""
    return "".join(char for char in text if not _is_mark(char))


def _is_mark(char: str) -> bool:
    return unicodedata.category(char).startswith("M")


def find(category: Category, name: str) -> str:
    """The slug of the entry called ``name`` in ``category``, by slug or name."""
    wanted = key(unmarked(name))
    if category == "items":
        wanted = _ALSO_CALLED.get(wanted, wanted)
    entries = [
        *((entry.slug, entry.name) for entry in _own(category).values()),
        *((slug, title) for kind, slug, title in index() if kind == category),
    ]
    # Two entries can share a name: the Spell Scrolls do. A slug is exact.
    for part in (0, 1):
        for entry in entries:
            if wanted == key(entry[part]):
                return entry[0]
    if category == "items" and (item := _worded_in_a_kit(name, wanted)):
        return item
    close = _suggestions(wanted, entries)
    hint = f" Did you mean {', '.join(close)}?" if close else " Use search_srd to find it."
    if category in ("items", "monsters"):
        kind = category.rstrip("s")
        hint += (
            f" {'An' if kind == 'item' else 'A'} {kind} of your own comes from create_{kind} first."
        )
    singular = {"species": "species", "classes": "class", "subclasses": "subclass"}.get(
        category, category.rstrip("s")
    )
    raise GameError(f"The SRD has no {singular} called {name[:80]!r}.{hint}")


def _worded_in_a_kit(name: str, wanted: str) -> str | None:
    """The item of starting equipment as the SRD words it there: "Arcane Focus
    (crystal)", "20 Arrows" one at a time, or a kind of tool of the player's choice."""
    for kind, options in _KINDS_OF_TOOLS.items():
        if wanted.removesuffix("s") == kind or wanted.startswith(f"{kind} "):
            raise GameError(f"Choose which {name[:80]}: {', '.join(options)}.")
    outside, bracket, inside = name.partition("(")
    # An Arcane Focus (Quarterstaff) is a weapon, too, and carried as one.
    parts = [inside.rstrip(") "), outside] if bracket else []
    for title in (*parts, f"{name}s", name.strip().removesuffix("s")):
        slug = key(title).replace(" ", "-")
        slug = _ALSO_CALLED.get(key(title), slug).replace(" ", "-")
        if ("items", slug) in _slugs():
            return slug
    return None


@lru_cache
def _slugs() -> frozenset[tuple[Category, str]]:
    return frozenset((kind, slug) for kind, slug, _ in index())


def has(category: Category, name: str) -> bool:
    """Whether the SRD itself has an entry called ``name``."""
    wanted = key(name)
    return any(kind == category and wanted in (key(s), key(t)) for kind, s, t in index())


def _suggestions(wanted: str, entries: Iterable[tuple[str, str]]) -> list[str]:
    slugs = {key(slug): slug for slug, _ in entries}
    words = set(wanted.split())
    sharing = [slug for title, slug in slugs.items() if words & set(title.split())]
    return list(dict.fromkeys([*close_names(wanted, slugs.values()), *sharing]))[:8]


def close_names(wanted: str, slugs: Iterable[str]) -> list[str]:
    """The slugs spelled most like ``wanted`` as a whole, the closest first."""
    titles = {key(slug): slug for slug in slugs}
    return [titles[title] for title in difflib.get_close_matches(wanted, titles, n=5, cutoff=0.6)]


# ── entries ──────────────────────────────────────────────────────────────────


def entry_text(name: str, category: Category | None = None) -> str:
    """The whole entry as text. Without a category, the first that has it."""
    kind = _category_of(name, category)
    slug = find(kind, name)
    return f"{full_text(kind, slug)}\n{SOURCE}"


def full_text(category: Category, slug: str) -> str:
    """An entry written out: its name, its facts and its rules text."""
    entry = lookup(category, slug)
    write = _WRITERS.get(category, _write_plain)
    return "\n".join([f"{entry.name} ({category}, {slug})", *filter(None, write(entry))])


def _category_of(name: str, category: Category | None) -> Category:
    wanted = key(name)
    entries = [entry for entry in index() if category in (None, entry[0])]
    for kind, slug, title in entries:
        if wanted in (key(slug), key(title)):
            return kind
    close = _suggestions(wanted, ((slug, title) for _, slug, title in entries))
    hint = f" Did you mean {', '.join(close)}?" if close else " Use search_srd to find it."
    where = f" in {category}" if category else ""
    raise GameError(
        f"SRD 5.2 has no entry called {name[:80]!r}{where}.{hint} A campaign's own items and "
        "monsters are in find_items and find_monsters."
    )


def _write_plain(entry: Any) -> list[str]:
    return [_text(entry)]


def _text(entry: Any) -> str:
    return plain(
        entry.description,
        Speaker(name=entry.name, activities=getattr(entry, "activities", ())),
    )


def challenge(cr: float) -> str:
    return _FRACTIONS.get(cr, f"{cr:g}")


def spell_kind(spell: Any) -> str:
    """ "level 3, Evocation"."""
    level = "cantrip" if spell.level == 0 else f"level {spell.level}"
    return f"{level}, {_SCHOOLS.get(str(spell.school), spell.school)}"


def _measure(units: str, value: int | None) -> str:
    """ "60 ft", "self", "10 minutes", "1 hour"."""
    unit = {"inst": "instantaneous", "perm": "until dispelled", "spec": "special"}.get(units, units)
    if value is None:
        return unit
    plural = "s" if value != 1 and unit not in ("ft", "mi") else ""
    return f"{value} {unit.replace('_', ' ')}{plural}"


def _write_spell(spell: Any) -> list[str]:
    components = ", ".join(sorted(str(c).upper()[:1] for c in spell.components))
    materials = f" ({spell.materials.value})" if spell.materials.value else ""
    casting = _measure(str(spell.casting_time.unit), spell.casting_time.value)
    if spell.casting_time.condition:
        casting += f", {plain(spell.casting_time.condition)}"
    duration = _measure(str(spell.duration.units), spell.duration.value)
    return [
        f"{_sentence(spell_kind(spell))}{', ritual' if spell.ritual else ''}",
        f"Casting time: {casting}. Range: {_measure(str(spell.range.units), spell.range.value)}. "
        f"Components: {components or 'none'}{materials}. "
        f"Duration: {'concentration, up to ' if spell.concentration else ''}{duration}.",
        _text(spell),
    ]


def item_text(slug: str) -> str:
    """A whole item, the SRD's or the campaign's own."""
    item = lookup("items", slug)
    source = HOMEBREW if is_own("items", slug) else SOURCE
    return "\n".join([f"{item.name} ({slug})", *filter(None, _write_item(item)), source])


def item_words(item: Any) -> str:
    """What there is to read of an item under its name, for the search."""
    return "\n".join(filter(None, _write_item(item)))


def item_facts(item: Any) -> str:
    """Rarity, weight, price and the numbers of a weapon or armor, on one line."""
    facts = [str(getattr(item.rarity, "value", item.rarity))]
    if item.requires_attunement:
        facts.append("requires attunement")
    if item.weight:
        facts.append(f"{item.weight:g} lb")
    if item.cost_gp:
        facts.append(f"{item.cost_gp:,.10g} GP")
    stats = {"weapon": _weapon_line, "armor": _armor_line}.get(item.item_kind)
    return "; ".join([", ".join(facts), *([stats(item)] if stats else [])])


def _write_item(item: Any) -> list[str]:
    text = _text(item)
    if item.item_kind == "weapon" and "Attack Roll:" in text:
        text = ""  # the line above says it with the weapon's own numbers
    return [_sentence(item_facts(item)), text]


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def _weapon_line(weapon: Any) -> str:
    damage = " plus ".join(f"{p.dice} {p.damage_type}" for p in weapon.damage_parts) or "none"
    if weapon.versatile_damage is not None:
        damage += f" ({weapon.versatile_damage.dice} with two hands)"
    parts = [str(weapon.weapon_category).replace("_", " ").capitalize(), f"damage {damage}"]
    if weapon.magical_bonus:
        parts.append(f"+{weapon.magical_bonus} to attack and damage rolls")
    if weapon.range is not None and weapon.range.value:
        far = f"/{weapon.range.long}" if weapon.range.long else ""
        parts.append(f"range {weapon.range.value}{far} ft")
    if weapon.properties:
        parts.append(", ".join(sorted(str(p).replace("_", " ") for p in weapon.properties)))
    if weapon.mastery:
        parts.append(f"mastery: {weapon.mastery}")
    return "; ".join(parts)


def _armor_line(armor: Any) -> str:
    kind = str(armor.armor_category)
    if kind == "shield":
        return f"Shield: +{armor.base_ac + armor.magical_bonus} AC"
    dexterity = {None: " + Dexterity modifier", 0: ""}.get(
        armor.dex_bonus_max, f" + Dexterity modifier (at most {armor.dex_bonus_max})"
    )
    parts = [f"{kind.capitalize()} armor: AC {armor.base_ac + armor.magical_bonus}{dexterity}"]
    if armor.strength_min:
        parts.append(f"needs Strength {armor.strength_min}")
    if armor.stealth_disadvantage:
        parts.append("Disadvantage on Stealth")
    return "; ".join(parts)


# ── monsters ─────────────────────────────────────────────────────────────────


def _modifiers(monster: Any) -> dict[str, int]:
    return {code: (getattr(monster.ability_scores, code) - 10) // 2 for code in ABILITY_ALIASES}


def _write_monster(monster: Any) -> list[str]:
    return stat_block(monster, f"CR {challenge(monster.cr)}")


def stat_block(
    monster: Any, rating: str, *, by_hand: Callable[[Any], bool] = lambda _: False
) -> list[str]:
    """A stat block's lines. A trait or action that is ``by_hand`` gets a mark:
    the engine plays nothing of it."""
    modifiers = _modifiers(monster)
    scores = ", ".join(
        f"{code.upper()} {getattr(monster.ability_scores, code)} ({signed(modifier)})"
        for code, modifier in modifiers.items()
    )
    size, kind = str(monster.creature_size), str(monster.creature_type)
    return [
        f"{size.capitalize()} {kind}, {monster.alignment or 'unaligned'}",
        f"AC {monster.ac or 10}, HP {monster.hp}"
        f"{f' ({monster.hp_dice})' if monster.hp_dice else ''}, "
        f"Speed {_filled(monster.movement, ' ft')}",
        scores,
        _labelled("Saving throws", _filled(monster.saving_throws, sign=True)),
        _labelled("Skills", _filled(monster.skills, sign=True)),
        _labelled("Vulnerable to", ", ".join(monster.damage_vulnerabilities)),
        _labelled("Resistant to", ", ".join(monster.damage_resistances)),
        _labelled(
            "Immune to", ", ".join([*monster.damage_immunities, *monster.condition_immunities])
        ),
        _labelled("Senses", _filled(monster.senses)),
        _labelled("Languages", ", ".join(monster.languages)),
        f"{rating}, Proficiency Bonus {signed(monster.proficiency_bonus)}",
        *_acts("Traits", monster.special_abilities, monster, modifiers, by_hand),
        *_acts("Actions", monster.actions, monster, modifiers, by_hand),
        *_acts(
            f"Legendary actions ({monster.legendary_action_uses or 0} per round)",
            monster.legendary_actions,
            monster,
            modifiers,
            by_hand,
        ),
    ]


def _labelled(label: str, text: str) -> str:
    return f"{label}: {text}" if text else ""


def _filled(block: BaseModel, unit: str = "", *, sign: bool = False) -> str:
    """The numbers a stat-block section sets: "walk 30 ft, fly 60 ft"."""
    return ", ".join(
        f"{key.replace('_', ' ')} {signed(value) if sign else value}{unit}"
        for key, value in block
        if isinstance(value, int) and not isinstance(value, bool)
    )


def _acts(
    title: str,
    acts: list[Any],
    monster: Any,
    modifiers: dict[str, int],
    by_hand: Callable[[Any], bool],
) -> list[str]:
    if not acts:
        return []
    lines = [f"{title}:"]
    for act in acts:
        speaker = Speaker(
            name=monster.name,
            modifiers=modifiers,
            proficiency_bonus=monster.proficiency_bonus,
            spellcasting_ability=monster.spellcasting_ability,
            activities=act.activities,
        )
        notes = {
            "bonus_action": "Bonus Action",
            "reaction": "Reaction",
        }.get(str(act.kind), "")
        recharge = f"Recharge {act.recharge}" if act.recharge else ""
        daily = f"{act.uses_per_day}/Day" if act.uses_per_day else ""
        hand = "storyteller" if by_hand(act) else ""
        extra = ", ".join(filter(None, [notes, recharge, daily, hand]))
        lines.append(
            f"- {act.name}{f' ({extra})' if extra else ''}: {plain(act.description, speaker)}"
        )
    return lines


# ── character options ────────────────────────────────────────────────────────


def _granted(entry: Any) -> str:
    return ", ".join(f"{ref.slug} (level {ref.level})" for ref in _by_level(entry))


def _by_level(entry: Any) -> list[Any]:
    return sorted(entry.granted_features, key=lambda ref: ref.level)


def _choices(entry: Any) -> list[str]:
    """Each pick from a list, in the words ``add_character`` takes."""
    lines = []
    for choice in entry.feature_choices:
        when = ", ".join(
            f"{step.count} at level {step.level}" for step in choice.schedule if step.count
        )
        lines.append(f"Choose {when}: {', '.join(ref.slug for ref in choice.pool)}")
    return lines


def _abilities(codes: Collection[str]) -> list[str]:
    """The abilities in the order of a character sheet: the data has them in none."""
    return [name for code, name in ABILITY_ALIASES.items() if code in codes]


def _write_class(entry: Any) -> list[str]:
    saves = ", ".join(_abilities(entry.saving_throws)).title()
    return [
        f"Hit Point Die {entry.hit_die}, saving throws {saves}",
        _labelled("Subclasses", ", ".join(entry.subclass_identifiers)),
        _labelled("Features", _granted(entry)),
        *_choices(entry),
        _text(entry),
    ]


def _write_subclass(entry: Any) -> list[str]:
    return [
        f"Subclass of {entry.class_identifier}",
        _labelled("Features", _granted(entry)),
        *_choices(entry),
        _text(entry),
    ]


def _write_background(entry: Any) -> list[str]:
    options = ", ".join(_abilities(entry.ability_options.options))
    return [
        f"Ability increases (+2 and +1, or +1 to all three): {options}",
        _labelled("Origin feat", entry.starting_feat_slug or ""),
        _text(entry),
    ]


_WRITERS: dict[Category, Callable[[Any], list[str]]] = {
    "spells": _write_spell,
    "items": _write_item,
    "monsters": _write_monster,
    "classes": _write_class,
    "subclasses": _write_subclass,
    "backgrounds": _write_background,
}


def starting_equipment(category: Category, slug: str) -> str:
    """The options a class or a background gives, as the SRD words them."""
    found = re.search(r"Choose A.*", text_of(category, slug))
    return found[0] if found else "nothing"


def text_of(category: Category, slug: str) -> str:
    """An entry's rules text alone."""
    return _text(lookup(category, slug))


__all__ = [
    "CATEGORIES",
    "HOMEBREW",
    "SOURCE",
    "Category",
    "challenge",
    "clean_name",
    "close_names",
    "entry_text",
    "find",
    "full_text",
    "has",
    "index",
    "is_own",
    "item_facts",
    "item_text",
    "item_words",
    "key",
    "library",
    "lookup",
    "marked",
    "own_items",
    "own_monsters",
    "spell_kind",
    "starting_equipment",
    "stat_block",
    "text_of",
    "unmarked",
    "use_items",
    "use_monsters",
    "without_marks",
]
