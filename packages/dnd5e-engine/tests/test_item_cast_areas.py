"""An item whose one resolved activity casts a spell targets as that spell.

SRD 5.2 Necklace of Fireballs: "You can take a Magic action to detach a bead
and throw it up to 60 feet away. When it reaches the end of its trajectory,
the bead detonates as a level 3 Fireball (save DC 15)."

SRD 5.2 Wand of Fireballs: "you can expend no more than 3 charges to cast
Fireball (save DC 15) from it. For 1 charge, you cast the level 3 version of
the spell."

SRD 5.2 Fireball: "Each creature in a 20-foot-radius Sphere centered on that
point makes a Dexterity saving throw."

SRD 5.2 Wand of Magic Missiles: "you can expend no more than 3 charges to cast
Magic Missile from it. For 1 charge, you cast the level 1 version of the spell.
You can increase the spell's level by 1 for each additional charge you
expend."

SRD 5.2 Magic Missile: "You create three glowing darts of magical force. Each
dart strikes a creature of your choice that you can see within range ... you
can direct them to hit one creature or several. Using a Higher-Level Spell
Slot. The spell creates one more dart for each spell slot level above 1."

An item may give the spell an area of its own, which its ``cast`` activity
carries as a target override. SRD 5.2 Cloak of Arachnida: "You can cast Web (save
DC 13). The web created by the spell fills twice its normal area." SRD 5.2 Wand
of Fear: "Fear (60-foot Cone)", 3 charges.
"""

from __future__ import annotations

from collections import Counter

from dnd5e_srd_data.loader import BundledAssetLoader

from dnd5e_engine import PlayerIntent, preview_area
from dnd5e_engine.areas import area_activity
from dnd5e_engine.events import AreaTargeted, CastFailed, DamageApplied, SaveRolled
from dnd5e_engine.orchestrator import _area_plan, _item_charges_spent
from dnd5e_engine.spatial import cell_id
from tests.c20_support import act, combatant, events, foe, pc, start

_HERO = "char:hero"


def _three_foes():
    """Two foes 5 feet apart at 5,5 and 6,5, and a third 25 feet from 5,5."""
    return [
        foe(entity_id="mon:a", zone_id=cell_id(5, 5), initiative=3),
        foe(entity_id="mon:b", zone_id=cell_id(6, 5), initiative=2),
        foe(entity_id="mon:c", zone_id=cell_id(0, 5), initiative=1),
    ]


def _use(handle, item_id: str, **intent) -> None:
    act(handle, _HERO, intent_type="use_item", item_id=item_id, **intent)


def _fireball_lands_on_a_and_b(live, item_id: str) -> None:
    [area] = events(live, AreaTargeted)
    assert (area.source_id, area.shape, area.size_ft, area.origin) == (
        item_id,
        "sphere",
        20,
        cell_id(5, 5),
    )
    assert sorted(area.affected_ids) == ["mon:a", "mon:b"]
    assert sorted(e.target_id for e in events(live, SaveRolled)) == ["mon:a", "mon:b"]
    assert {e.target_id for e in events(live, DamageApplied)} == {"mon:a", "mon:b"}
    assert combatant(live, "mon:c").hp_current == combatant(live, "mon:c").hp_max


def test_a_necklace_bead_detonates_as_a_fireball_sphere() -> None:
    handle, live = start([pc()], seed=3, encounter=_three_foes())
    _use(handle, "necklace-of-fireballs", target_id="mon:a")
    _fireball_lands_on_a_and_b(live, "necklace-of-fireballs")


def test_a_wand_of_fireballs_casts_a_fireball_sphere_for_one_charge() -> None:
    handle, live = start(
        [pc(attuned_items=("wand-of-fireballs",))], seed=3, encounter=_three_foes()
    )
    _use(handle, "wand-of-fireballs", target_id="mon:a")
    _fireball_lands_on_a_and_b(live, "wand-of-fireballs")
    assert _item_charges_spent(live, _HERO, "wand-of-fireballs") == 1


def test_an_upcast_wand_of_fireballs_still_places_its_sphere() -> None:
    handle, live = start(
        [pc(attuned_items=("wand-of-fireballs",))], seed=3, encounter=_three_foes()
    )
    _use(handle, "wand-of-fireballs", target_id="mon:a", charges_to_spend=3)
    _fireball_lands_on_a_and_b(live, "wand-of-fireballs")
    assert _item_charges_spent(live, _HERO, "wand-of-fireballs") == 3


def _darts(live) -> Counter[str]:
    return Counter(e.target_id for e in events(live, DamageApplied))


def test_three_named_creatures_each_take_one_dart() -> None:
    handle, live = start([pc()], seed=3, encounter=_three_foes())
    _use(handle, "wand-of-magic-missiles", target_ids=["mon:a", "mon:b", "mon:c"])
    assert _darts(live) == Counter({"mon:a": 1, "mon:b": 1, "mon:c": 1})
    assert events(live, AreaTargeted) == []


def test_a_lone_target_takes_all_three_darts() -> None:
    handle, live = start([pc()], seed=3, encounter=_three_foes())
    _use(handle, "wand-of-magic-missiles", target_id="mon:a")
    assert _darts(live) == Counter({"mon:a": 3})


def test_each_extra_charge_adds_a_dart() -> None:
    handle, live = start([pc()], seed=3, encounter=_three_foes())
    _use(handle, "wand-of-magic-missiles", target_id="mon:b", charges_to_spend=3)
    assert _darts(live) == Counter({"mon:b": 5})
    assert _item_charges_spent(live, _HERO, "wand-of-magic-missiles") == 3


def test_a_robe_star_casts_the_level_5_magic_missile() -> None:
    """SRD 5.2 Robe of Stars: "you can take a Magic action to remove one of
    the stars and expend it to cast the level 5 version of Magic Missile":
    seven darts, all at a lone target."""
    handle, live = start([pc(attuned_items=("robe-of-stars",))], seed=3, encounter=_three_foes())
    _use(handle, "robe-of-stars", target_id="mon:a")
    assert _darts(live) == Counter({"mon:a": 7})


def test_an_upcast_wand_splits_its_darts_across_named_creatures() -> None:
    handle, live = start([pc()], seed=3, encounter=_three_foes())
    _use(
        handle,
        "wand-of-magic-missiles",
        target_ids=["mon:a", "mon:b", "mon:c", "mon:a"],
        charges_to_spend=2,
    )
    assert _darts(live) == Counter({"mon:a": 2, "mon:b": 1, "mon:c": 1})


def test_more_named_creatures_than_darts_is_refused_with_no_charge_spent() -> None:
    handle, live = start(
        [pc()],
        seed=3,
        encounter=[*_three_foes(), foe(entity_id="mon:d", zone_id=cell_id(9, 9), initiative=0)],
    )
    _use(handle, "wand-of-magic-missiles", target_ids=["mon:a", "mon:b", "mon:c", "mon:d"])
    assert [e.reason for e in events(live, CastFailed)] == ["target_invalid"]
    assert events(live, DamageApplied) == []
    assert _item_charges_spent(live, _HERO, "wand-of-magic-missiles") == 0


def test_a_multi_activity_item_with_no_activity_chosen_never_places_an_area() -> None:
    """The Horn of Blasting's blast, object damage, explosion roll and
    misfire damage are alternatives and none is charged, so a use naming no
    ``activity_id`` resolves all four and is ambiguous: no area, although its
    first templated activity (the blast's 30-foot Cone) would place one.
    Naming one cast on the Hat of Many Spells (its Fireball) is not
    ambiguous and places that spell's sphere."""
    loader = BundledAssetLoader()
    horn = loader.get_item("horn-of-blasting")
    hat = loader.get_item("hat-of-many-spells")
    assert horn is not None
    assert hat is not None
    unchosen = PlayerIntent(intent_type="use_item", item_id=horn.slug, target_id="mon:a")
    blast = area_activity(horn.activities)
    assert blast is not None
    assert blast.id == "FMTcQOb5MZKBohdN"
    assert not any(a.kind == "attack" for a in horn.activities)
    assert _area_plan(unchosen, list(horn.activities)) is None
    fireball = [a for a in hat.activities if a.id == "1Oov0JtLLqUAI5g2"]
    chosen = PlayerIntent(
        intent_type="use_item",
        item_id=hat.slug,
        activity_id="1Oov0JtLLqUAI5g2",
        target_id="mon:a",
    )
    plan = _area_plan(chosen, fireball)
    assert plan is not None
    assert plan.template is not None
    assert (plan.template.shape, plan.template.size_ft) == ("sphere", 20)


def test_a_chosen_fireball_on_a_multi_activity_item_places_its_sphere() -> None:
    handle, live = start(
        [pc(attuned_items=("hat-of-many-spells",))], seed=3, encounter=_three_foes()
    )
    _use(handle, "hat-of-many-spells", target_id="mon:a", activity_id="1Oov0JtLLqUAI5g2")
    _fireball_lands_on_a_and_b(live, "hat-of-many-spells")


def test_a_single_target_item_cast_resolves_as_before() -> None:
    """The Circlet of Blasting's Scorching Ray is an attack: one creature,
    the same seeded log as before item casts placed areas."""
    handle, live = start(
        [pc()],
        seed=5,
        encounter=[
            foe(entity_id="mon:a", zone_id=cell_id(3, 0)),
            foe(entity_id="mon:b", zone_id=cell_id(4, 0), initiative=2),
        ],
    )
    before = len(live.event_log)
    _use(handle, "circlet-of-blasting", target_id="mon:a")
    assert [e.model_dump() for e in live.event_log[before:]] == [
        {
            "type": "intent_submitted",
            "actor_id": "char:hero",
            "intent_type": "use_item",
            "spell_id": None,
            "target_id": "mon:a",
            "item_id": "circlet-of-blasting",
            "feature_id": None,
        },
        {
            "type": "attack_rolled",
            "attacker_id": "char:hero",
            "target_id": "mon:a",
            "roll_total": 25,
            "advantage": "normal",
            "is_crit": True,
            "is_hit": True,
            "is_opportunity_attack": False,
            "natural": 20,
            "dice": [20],
            "modifier": 5,
            "sources": [],
            "advantage_sources": [],
            "disadvantage_sources": [],
        },
        {
            "type": "damage_applied",
            "target_id": "mon:a",
            "amount": 18,
            "damage_type": "fire",
            "is_overkill": False,
            "source_id": None,
            "is_crit": True,
            "knock_out": False,
            "hit_continues": False,
            "roll": {
                "dice": (
                    {
                        "die_size": 6,
                        "faces": (3, 6, 3, 6),
                        "role": "damage",
                        "minimum": 1,
                        "multiplier": 1,
                    },
                ),
                "flat_bonus": 0,
                "total": 18,
            },
        },
        {"type": "turn_phase", "actor_id": "char:hero", "phase": "turn_end", "round_number": 1},
        {"type": "turn_ended", "actor_id": "char:hero"},
        {"type": "turn_started", "actor_id": "mon:b"},
        {"type": "turn_phase", "actor_id": "mon:b", "phase": "turn_start", "round_number": 1},
    ]


# ── an area the item states for the spell it casts ───────────────────────────

_FEAR_OF_THE_WAND = "9c7SNgBZU2KJjgFg"


def _in_a_row(*cols: int):
    """One foe in row 0 at each column, east of the hero at 0,0."""
    return [
        foe(entity_id=f"mon:{col}", zone_id=cell_id(col, 0), initiative=col + 1) for col in cols
    ]


def _place(item_id: str, cols: tuple[int, ...], **intent) -> AreaTargeted:
    """Use ``item_id`` eastward: the area it reports, which ``preview_area``
    announced beforehand and whose creatures are the ones that save."""
    handle, live = start([pc(attuned_items=(item_id,))], seed=3, encounter=_in_a_row(*cols))
    intent = {"intent_type": "use_item", "item_id": item_id, "direction": (1, 0)} | intent
    preview = preview_area(handle, _HERO, PlayerIntent(**intent))
    act(handle, _HERO, **intent)
    [area] = events(live, AreaTargeted)
    assert preview is not None
    assert (preview.shape, preview.size_ft, preview.origin, preview.direction) == (
        area.shape,
        area.size_ft,
        area.origin,
        area.direction,
    )
    assert list(preview.affected_ids) == area.affected_ids
    assert {e.target_id for e in events(live, SaveRolled)} == set(area.affected_ids)
    return area


def test_the_cloak_of_arachnidas_web_fills_twice_the_spells_cube() -> None:
    """Foes 20, 40 and 45 feet away: the spell's own 20-foot Cube reaches the
    first alone."""
    area = _place("cloak-of-arachnida", (4, 8, 9))
    assert (area.shape, area.size_ft) == ("cube", 40)
    assert sorted(area.affected_ids) == ["mon:4", "mon:8"]


def test_the_wand_of_fear_casts_a_60_foot_cone() -> None:
    """Foes 30 and 45 feet away: the spell's own 30-foot Cone reaches the first
    alone."""
    area = _place("wand-of-fear", (6, 9), activity_id=_FEAR_OF_THE_WAND)
    assert (area.shape, area.size_ft) == ("cone", 60)
    assert sorted(area.affected_ids) == ["mon:6", "mon:9"]


def test_the_plain_spells_keep_their_own_areas() -> None:
    for spell_id, level, shape, size_ft in (("web", 2, "cube", 20), ("fear", 3, "cone", 30)):
        handle, live = start(
            [
                pc(
                    class_slug="wizard",
                    character_level=5,
                    spells_known=[spell_id],
                    spell_slots={level: 1},
                )
            ],
            seed=3,
            encounter=_in_a_row(4, 8),
        )
        act(
            handle,
            _HERO,
            intent_type="cast_spell",
            spell_id=spell_id,
            slot_level=level,
            direction=(1, 0),
        )
        [area] = events(live, AreaTargeted)
        assert (area.shape, area.size_ft, area.affected_ids) == (shape, size_ft, ["mon:4"])


def _planned(override: dict):
    """The area activity a Cloak of Arachnida whose cast is changed by
    ``override`` would place, and the Web spell's own."""
    loader = BundledAssetLoader()
    cloak = loader.get_item("cloak-of-arachnida")
    web = loader.get_spell("web")
    assert cloak is not None
    assert web is not None
    [cast] = [a for a in cloak.activities if a.kind == "cast"]
    cast = type(cast).model_validate(cast.model_dump(by_alias=True) | override)
    intent = PlayerIntent(intent_type="use_item", item_id=cloak.slug, direction=(1, 0))
    plan = _area_plan(intent, [cast])
    assert plan is not None
    return plan.activity, area_activity(web.activities)


def test_an_override_brings_its_range_where_it_states_one() -> None:
    stated, web = _planned({"range": {"override": True, "units": "ft", "value": "120"}})
    assert (stated.range.units, stated.range.value) == ("ft", "120")
    unstated, _ = _planned({"range": {"override": False, "units": "ft", "value": "120"}})
    assert unstated.range == web.range
    # Whom the area affects is still the spell's to say.
    assert stated.target.affects == unstated.target.affects == web.target.affects


def test_an_override_without_a_template_keeps_the_spells_area() -> None:
    """Upstream also overrides who is targeted (Boots of Levitation: self)."""
    for target in (
        {"override": True, "affects": {"type": "self"}},
        {"override": False, "template": {"type": "cube", "size": "40"}},
    ):
        planned, web = _planned({"target": target})
        assert planned == web
