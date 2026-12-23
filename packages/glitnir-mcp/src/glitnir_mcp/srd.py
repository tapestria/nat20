"""The rules reference: finding SRD 5.2 entries and writing them out."""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable, Iterable, Mapping
from contextvars import ContextVar
from functools import lru_cache
from types import MappingProxyType
from typing import Any, Literal, get_args

from dnd5e_engine import configure_lib_loader
from dnd5e_srd_data import BundledAssetLoader
from dnd5e_srd_data.schema.item import Item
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
MAX_RESULTS = 20
SOURCE = "Source: System Reference Document 5.2, Wizards of the Coast LLC, CC-BY-4.0."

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


# The made-up items of the campaign this call is about. The engine reads items
# through one loader for the whole process, and a server plays many campaigns at
# once, each call in a context of its own.
_OWN_ITEMS: ContextVar[Mapping[str, Item]] = ContextVar("own_items", default=MappingProxyType({}))


def use_items(items: Iterable[Item]) -> None:
    """Make these the campaign's own items for the rest of this call."""
    _OWN_ITEMS.set({item.slug: item for item in items})


def own_items() -> Mapping[str, Item]:
    return _OWN_ITEMS.get()


class _Library(BundledAssetLoader):
    """The bundled SRD, each entry read from disk once. Replaying a fight asks
    for the same few entries hundreds of times. A campaign's own items join it."""

    def __init__(self) -> None:
        super().__init__()
        for getter in (
            "get_monster",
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

    def get_item(self, slug: str) -> Any:
        return own_items().get(slug) or self._srd_item(slug)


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
def _index() -> tuple[tuple[Category, str, str], ...]:
    """Every entry as ``(category, slug, name)``."""
    return tuple(
        (category, slug, lookup(category, slug).name)
        for category in CATEGORIES
        for slug in library().list_slugs(category)
    )


def key(text: str) -> str:
    """Letters, digits and single spaces: "Mage's Armor" and "mages-armor" meet."""
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"['\u2019]", "", text.lower())).strip()


def find(category: Category, name: str) -> str:
    """The slug of the entry called ``name`` in ``category``, by slug or name."""
    wanted = key(name)
    entries = [(slug, title) for kind, slug, title in _index() if kind == category]
    if category == "items":
        entries = [*((item.slug, item.name) for item in own_items().values()), *entries]
    # Two entries can share a name: the Spell Scrolls do. A slug is exact.
    for part in (0, 1):
        for entry in entries:
            if wanted == key(entry[part]):
                return entry[0]
    close = _suggestions(wanted, entries)
    hint = f" Did you mean {', '.join(close)}?" if close else " Use search_srd to find it."
    if category == "items":
        hint += " An item of your own comes from create_item first."
    singular = {"species": "species", "classes": "class", "subclasses": "subclass"}.get(
        category, category.rstrip("s")
    )
    raise GameError(f"The SRD has no {singular} called {name[:80]!r}.{hint}")


def has(category: Category, name: str) -> bool:
    """Whether the SRD itself has an entry called ``name``."""
    wanted = key(name)
    return any(kind == category and wanted in (key(s), key(t)) for kind, s, t in _index())


def _suggestions(wanted: str, entries: Iterable[tuple[str, str]]) -> list[str]:
    slugs = {key(slug): slug for slug, _ in entries}
    words = set(wanted.split())
    sharing = [slug for title, slug in slugs.items() if words & set(title.split())]
    close = [slugs[title] for title in difflib.get_close_matches(wanted, slugs, n=5, cutoff=0.6)]
    return list(dict.fromkeys([*close, *sharing]))[:8]


# ── search ───────────────────────────────────────────────────────────────────


def search(query: str, category: Category | None = None) -> str:
    """The entries whose name or text matches ``query``, best first."""
    words = key(query).split()
    if not words:
        raise GameError("Give a word or a name to search for.")
    scored = sorted(
        (
            (score, title, kind, slug)
            for kind, slug, title in _index()
            if category in (None, kind) and (score := _score(words, title, kind, slug))
        ),
        key=lambda row: (-row[0], row[1]),
    )
    if not scored:
        close = _suggestions(key(query), ((s, t) for k, s, t in _index() if category in (None, k)))
        hint = f" Close names: {', '.join(close)}." if close else ""
        return f"Nothing in SRD 5.2 matches {query[:80]!r}.{hint}"
    lines = [
        f"- {title} ({kind}): {slug}{_summary(kind, slug)}"
        for _, title, kind, slug in scored[:MAX_RESULTS]
    ]
    more = len(scored) - MAX_RESULTS
    if more > 0:
        lines.append(f"{more} more match. Add a word or a category to narrow it down.")
    return "\n".join([*lines, SOURCE])


def _score(words: list[str], title: str, kind: Category, slug: str) -> int:
    """3 for the exact name, 2 for a name holding every word, 1 for a text
    holding every word, 0 for no match."""
    name = key(title)
    if name == " ".join(words):
        return 3
    if all(word in name for word in words):
        return 2
    text = key(lookup(kind, slug).description)
    return int(all(f" {word}" in f" {text}" for word in words))


def _summary(kind: Category, slug: str) -> str:
    entry = lookup(kind, slug)
    if kind == "monsters":
        return f", {entry.creature_type}, CR {challenge(entry.cr)}, {entry.hp} HP"
    if kind == "spells":
        return f", {_spell_level(entry)}"
    return ""


# ── entries ──────────────────────────────────────────────────────────────────


def entry_text(name: str, category: Category | None = None) -> str:
    """The whole entry as text. Without a category, the first that has it."""
    kind = category or _category_of(name)
    slug = find(kind, name)
    entry = lookup(kind, slug)
    write = _WRITERS.get(kind, _write_plain)
    return "\n".join([f"{entry.name} ({kind}, {slug})", *filter(None, write(entry)), SOURCE])


def _category_of(name: str) -> Category:
    wanted = key(name)
    for kind, slug, title in _index():
        if wanted in (key(slug), key(title)):
            return kind
    close = _suggestions(wanted, ((slug, title) for _, slug, title in _index()))
    hint = f" Did you mean {', '.join(close)}?" if close else " Use search_srd to find it."
    raise GameError(f"SRD 5.2 has no entry called {name[:80]!r}.{hint}")


def _write_plain(entry: Any) -> list[str]:
    return [_text(entry)]


def _text(entry: Any) -> str:
    return plain(
        entry.description,
        Speaker(name=entry.name, activities=getattr(entry, "activities", ())),
    )


def challenge(cr: float) -> str:
    return _FRACTIONS.get(cr, f"{cr:g}")


def _spell_level(spell: Any) -> str:
    return "cantrip" if spell.level == 0 else f"level {spell.level}"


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
        f"{_spell_level(spell).capitalize()}, {_SCHOOLS.get(str(spell.school), spell.school)}"
        f"{', ritual' if spell.ritual else ''}",
        f"Casting time: {casting}. Range: {_measure(str(spell.range.units), spell.range.value)}. "
        f"Components: {components or 'none'}{materials}. "
        f"Duration: {'concentration, up to ' if spell.concentration else ''}{duration}.",
        _text(spell),
    ]


def item_text(slug: str) -> str:
    """A whole item, the SRD's or the campaign's own."""
    item = lookup("items", slug)
    own = slug in own_items()
    source = "Made for this campaign, not from the SRD." if own else SOURCE
    return "\n".join([f"{item.name} ({slug})", *filter(None, _write_item(item)), source])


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
        parts.append(", ".join(str(p).replace("_", " ") for p in weapon.properties))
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
    modifiers = _modifiers(monster)
    scores = ", ".join(
        f"{code.upper()} {getattr(monster.ability_scores, code)} ({signed(modifier)})"
        for code, modifier in modifiers.items()
    )
    size, kind = str(monster.creature_size), str(monster.creature_type)
    return [
        f"{size.capitalize()} {kind}, {monster.alignment or 'unaligned'}",
        f"AC {monster.ac or 10}, HP {monster.hp} ({monster.hp_dice}), "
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
        f"CR {challenge(monster.cr)}, Proficiency Bonus {signed(monster.proficiency_bonus)}",
        *_acts("Traits", monster.special_abilities, monster, modifiers),
        *_acts("Actions", monster.actions, monster, modifiers),
        *_acts(
            f"Legendary actions ({monster.legendary_action_uses or 0} per round)",
            monster.legendary_actions,
            monster,
            modifiers,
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


def _acts(title: str, acts: list[Any], monster: Any, modifiers: dict[str, int]) -> list[str]:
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
        extra = ", ".join(filter(None, [notes, recharge, daily]))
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


def _write_class(entry: Any) -> list[str]:
    saves = ", ".join(ABILITY_ALIASES[code].title() for code in entry.saving_throws)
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
    options = ", ".join(ABILITY_ALIASES[code] for code in entry.ability_options.options)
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


def text_of(category: Category, slug: str) -> str:
    """An entry's rules text alone."""
    return _text(lookup(category, slug))


__all__ = [
    "CATEGORIES",
    "SOURCE",
    "Category",
    "challenge",
    "entry_text",
    "find",
    "has",
    "item_facts",
    "item_text",
    "key",
    "library",
    "lookup",
    "own_items",
    "search",
    "text_of",
    "use_items",
]
