"""What a character owns: things gained and lost, armor put on, attunement, gold."""

from __future__ import annotations

from dnd5e_engine.rest import ITEM_USE_COUNTER_PREFIX

from glitnir_mcp import gear, srd
from glitnir_mcp.campaign import Campaign, Character
from glitnir_mcp.errors import GameError
from glitnir_mcp.items import MAX_ITEMS, CustomItem, use
from glitnir_mcp.prose import coins
from glitnir_mcp.roster import counted, refusal, sheet_of

MAX_CARRIED = 300


def change(
    character: Character,
    *,
    gain: dict[str, int],
    lose: dict[str, int],
    gold: float,
    wear: list[str],
    take_off: list[str],
    attuned_items: list[str] | None,
) -> str:
    """Apply one change to what the character owns, and say what changed."""
    if not (gain or lose or gold or wear or take_off or attuned_items is not None):
        raise GameError("Say what changes: gain, lose, gold, wear, take_off or attuned_items.")
    notes: list[str] = []
    worn, stowed = list(character.build.equipment), list(character.stowed)
    for name, count in lose.items():
        notes.append(_lose(character, worn, stowed, srd.find("items", name), count))
    for name, count in gain.items():
        notes.append(_gain(worn, stowed, srd.find("items", name), count))
    if len(worn) + len(stowed) > MAX_CARRIED:
        raise GameError(f"A character carries up to {MAX_CARRIED} things.")
    for name in take_off:
        notes.append(_take_off(character, worn, stowed, srd.find("items", name)))
    for name in wear:
        notes.append(_wear(character, worn, stowed, srd.find("items", name)))
    if gold:
        notes.append(_pay(character, gold))
    _commit(character, worn, stowed, attuned_items)
    if gain or gold:
        character.kit_due = False
    if attuned_items is not None:
        notes.append(f"attuned to {counted(character.build.attuned_items) or 'nothing'}")
    return f"{character.name}: {'; '.join(notes)}."


def _commit(
    character: Character, worn: list[str], stowed: list[str], attuned_items: list[str] | None
) -> None:
    """Take the change over, if the rules accept the character it makes."""
    if attuned_items is None:
        attuned = [slug for slug in character.build.attuned_items if slug in worn]
    else:
        attuned = [srd.find("items", name) for name in attuned_items]
    refused_before = refusal(character) is not None
    character.stowed = stowed
    character.build = character.build.model_copy(
        update={"equipment": tuple(worn), "attuned_items": tuple(attuned)}
    )
    _recheck(character, refused_before=refused_before)


def _recheck(character: Character, *, refused_before: bool = False) -> None:
    """Refuse what the rules don't allow the character to wear or attune to.
    Hit Points never stand above the new maximum."""
    try:
        character.hp = min(character.hp, sheet_of(character).hp_max)
    except GameError as exc:
        if refused_before:
            raise  # the change isn't at fault
        raise GameError(f"The rules refuse this for {character.name}: {exc.__cause__}.") from exc


def _lose(character: Character, worn: list[str], stowed: list[str], slug: str, count: int) -> str:
    owned = worn.count(slug) + stowed.count(slug)
    if owned < count:
        have = counted([*worn, *stowed]) or "nothing"
        raise GameError(f"{character.name} has {owned or 'no'} {slug}. They have: {have}.")
    for _ in range(count):
        (stowed if slug in stowed else worn).remove(slug)
    if owned == count:
        character.counters.pop(ITEM_USE_COUNTER_PREFIX + slug, None)
    return f"loses {counted([slug] * count)}"


def _gain(worn: list[str], stowed: list[str], slug: str, count: int) -> str:
    entry = srd.lookup("items", slug)
    note = f"gains {counted([slug] * count)}"
    if entry.item_kind == "armor":
        stowed += [slug] * count
        note += " (in the pack; `wear` puts it on)"
    else:
        worn += [slug] * count
    if entry.requires_attunement:
        note += " (its magic needs attunement: a Short Rest, then attuned_items)"
    if gear.needs_a_hand(slug):
        note += (
            " (not all of it is applied for you: read its text, or make the exact version "
            "you want with create_item)"
        )
    return note


def _slot(slug: str) -> str | None:
    """What a piece of armor is worn as: there is room for one of each."""
    armor = srd.library().get_armor(slug)
    if armor is None:
        return None
    return "shield" if armor.armor_category == "shield" else "body"


def _take_off(character: Character, worn: list[str], stowed: list[str], slug: str) -> str:
    if slug not in worn or _slot(slug) is None:
        raise GameError(f"{character.name} doesn't wear {slug} as armor or a Shield.")
    worn.remove(slug)
    stowed.append(slug)
    return f"takes off {srd.marked(slug)}"


def _wear(character: Character, worn: list[str], stowed: list[str], slug: str) -> str:
    if slug in worn:
        raise GameError(f"{character.name} already has {slug} on or at hand.")
    if slug not in stowed:
        raise GameError(f"{character.name} doesn't have {slug}. Add it with `gain` first.")
    note = f"puts on {srd.marked(slug)}"
    for other in [other for other in worn if _slot(other) == _slot(slug)]:
        worn.remove(other)
        stowed.append(other)
        note += f" in place of {srd.marked(other)}"
    stowed.remove(slug)
    worn.append(slug)
    if lacking := gear.without_training(slug, sheet_of(character).armor_training):
        note += f" {lacking}"
    return note


def _pay(character: Character, gold: float) -> str:
    copper = round(gold * 100)
    if character.copper + copper < 0:
        raise GameError(
            f"{character.name} has {coins(character.copper)}, not enough for {coins(-copper)}."
        )
    character.copper += copper
    return f"{'gains' if copper > 0 else 'pays'} {coins(abs(copper))}"


def add_item(campaign: Campaign, item: CustomItem) -> str:
    """Put a made-up item in the campaign, in place of one with its name."""
    others = [other for other in campaign.items if other.slug != item.slug]
    replaces = len(others) < len(campaign.items)
    if replaces and campaign.fight is not None:
        raise GameError(f"{item.name} can't change during a fight. Wait until it is over.")
    if len(others) >= MAX_ITEMS:
        raise GameError(f"A campaign holds {MAX_ITEMS} items of its own. Reuse one of them.")
    # One the rules refuse already must not keep the item from everyone else.
    owners = [c for c in campaign.characters if replaces and refusal(c) is None]
    campaign.items = [*others, item]
    use(campaign.items)
    for character in owners:
        _recheck(character)
    return "Changed" if replaces else "Made"


__all__ = ["add_item", "change"]
