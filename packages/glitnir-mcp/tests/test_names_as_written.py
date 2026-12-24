"""Names as a player or the SRD's own text writes them, and what a reply says when a
thing on the sheet needs one more step."""

from __future__ import annotations

from typing import Any

import pytest

from tests.conftest import BROM, MIRA, Player


@pytest.mark.parametrize(
    ("written", "carried"),
    [
        (["8 Javelins", "20 Arrows"], "javelin x8, arrows"),
        (["great sword", "2 Handaxes"], "greatsword, handaxe x2"),
        (["splint", "healing potion"], "splint-armor, potion-of-healing"),
    ],
)
async def test_starting_gear_as_the_rules_print_it(
    player: Player, written: list[str], carried: str
) -> None:
    await player.begin({**BROM, "equipment": written})
    assert f"Carries: {carried}" in await player.play("get_campaign")


async def test_all_the_wrong_names_come_back_together(player: Player) -> None:
    await player.begin()
    text = await player.denied(
        "add_character", **{**BROM, "equipment": ["gaming set", "longsword", "lightsaber"]}
    )
    assert "Choose which gaming set: dice, dragonchess." in text
    assert "'lightsaber'" in text
    text = await player.denied("add_character", **{**MIRA, "spells": ["fierbolt", "magik misile"]})
    assert "'fierbolt'" in text and "'magik misile'" in text


async def test_a_species_with_its_words_in_the_other_order(player: Player) -> None:
    await player.begin({**MIRA, "species": "high elf"})
    assert "Elf, High" in await player.play("get_campaign")


async def test_a_plus_one_weapon_and_a_flame_tongue_need_a_base(player: Player) -> None:
    await player.begin(BROM)
    refused = await player.denied("change_inventory", character="Brom", gain={"+1 longsword": 1})
    assert "create_item: `base` longsword, `bonus` 1" in refused
    text = await player.play("change_inventory", character="Brom", gain={"flame tongue": 1})
    assert "its entry leaves open which weapon it is" in text
    assert "leaves open which weapon" in await player.play("find_items", query="flame tongue")
    await player.play("start_fight", monsters=["ogre"], distance_ft=5)
    refused = await player.denied(
        "fight_action", action="attack", weapon="flame tongue", targets=["Ogre"]
    )
    assert "make it with create_item on that `base`" in refused


async def test_a_part_of_a_feature_is_found_by_its_own_name(player: Player) -> None:
    for name in ("Turn Undead", "divine spark"):
        text = await player.call("get_srd_entry", name=name)
        assert text.startswith("Channel Divinity (features, channel-divinity-cleric)")


@pytest.mark.parametrize(
    ("initiate", "fits"),
    [
        ("magic-initiate:wizard:int:light, ray of frost:shield", True),
        ("magic-initiate:cleric:wis:guidance, sacred flame:guiding bolt", False),
    ],
)
async def test_a_backgrounds_magic_initiate_keeps_to_its_list(
    player: Player, initiate: str, fits: bool
) -> None:
    """SRD 5.2 Sage: "Feat: Magic Initiate (Wizard)"."""
    await player.begin()
    sage: dict[str, Any] = {**MIRA, "choices": [*MIRA["choices"], initiate]}
    if fits:
        text = await player.play("add_character", **sage)
        assert "magic-initiate:wizard:int:light,ray-of-frost:shield" in text
        assert "Magic Initiate spells" not in text
        return
    text = await player.denied("add_character", **sage)
    assert "Magic Initiate for the Wizard list, not the Cleric's" in text


async def test_a_wizard_with_a_second_class_is_told_of_the_book(player: Player) -> None:
    both: dict[str, Any] = {
        **MIRA,
        "class_levels": {"wizard": 3, "cleric": 1},
        "ability_scores": {"str": 8, "dex": 12, "con": 13, "int": 15, "wis": 14, "cha": 10},
        "spells": ["shield"],
    }
    await player.begin()
    text = await player.denied("add_character", **both)
    assert "A Wizard prepares shield from the book: put it in `spellbook` too." in text
    await player.play("add_character", **both, spellbook=["shield"])


async def test_a_potion_or_a_healing_spell_names_the_next_step(player: Player) -> None:
    await player.begin(BROM)
    text = await player.play("cast_or_use", character="Brom", item="potion of healing")
    assert text.endswith("Nobody is healed yet: call change_hp for that.")


async def test_guidance_is_added_to_a_check(player: Player) -> None:
    await player.begin(BROM)
    check = {"character": "Brom", "kind": "skill", "name": "arcana", "dc": 10}
    text = await player.play("make_check", **check, bonus="1d4")
    assert "bonus 1d4 (" in text
    assert "Can't read the dice" in await player.denied("make_check", **check, bonus="guidance")
