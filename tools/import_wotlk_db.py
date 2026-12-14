#!/usr/bin/env python3
"""Import a full WotLK 3.3.5a world database into the SQLite NPC tables.

The experimental worldserver keeps only the data it needs to place static NPCs
in front of the client: creature templates, spawn points, gossip menus, gossip
options and NPC text.  This tool reads the canonical CMaNGOS ``WoTLKDB`` dump
(``Full_DB/WoTLKDB_*.sql`` from ``cmangos/wotlk-db``) and fills those tables.

Without ``--dump`` the tool downloads the pinned ``cmangos/wotlk-db`` release
commit, verifies its SHA-256 and caches it under ``data/cache`` so every
checkout builds the same ``data/world.db``.  Pass ``--dump PATH`` to import an
already-downloaded ``.sql`` or ``.sql.gz`` file offline.

Usage::

    python tools/import_wotlk_db.py [--db data/world.db]
    python tools/import_wotlk_db.py --dump C:\\path\\WoTLKDB.sql.gz
    python tools/import_wotlk_db.py --vendors-only
    python tools/import_wotlk_db.py --gameobjects-only
    python tools/import_wotlk_db.py --events-only
    python tools/import_wotlk_db.py --loot-only
    python tools/import_wotlk_db.py --pools-only
    python tools/import_wotlk_db.py --spawn-entries-only
    python tools/import_wotlk_db.py --graveyards-only
    python tools/import_wotlk_db.py --npc-text-only

The world bank is separate from ``data/characters.db``; character rows are
never written to it.  ``--quests-only`` refreshes just the quest tables
(``quest_template`` and the creature/area-trigger quest relations) of an
existing database.

The import is idempotent: by default the creature/gossip/npc-text tables are
cleared first, so running it again always produces the same data and never
leaves the old nine-NPC demo population behind.  Character and account data are
never touched.  Stop the worldserver before importing so SQLite does not have to
contend with a live writer.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import time
import urllib.error
import urllib.request

root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, root)
sys.path.insert(0, os.path.join(root, "tools"))

import wotlk_dump

# The world bank is reproducible: everyone downloads the same CMaNGOS release
# commit and the SHA-256 below is verified before anything is imported.  Bump
# all four values together when intentionally upgrading the data set.
CMANGOS_REPO = "cmangos/wotlk-db"
CMANGOS_COMMIT = "5612dec4fd60cf029c424b27627f1c60be03e153"
CMANGOS_DUMP_FILE = "Full_DB/WoTLKDB_1_9_14092.sql.gz"
CMANGOS_DUMP_SIZE = 30_009_076
CMANGOS_DUMP_SHA256 = (
    "8a380e6807ccf4b301d1412bdcfbe459b9eb2190f2c5d2ddda902365d41299ac"
)

try:  # importing the package is only needed for the optional start-position report
    from src.world.character_db import _START_POSITIONS
except Exception:  # pragma: no cover - tool still works without the server package
    _START_POSITIONS = {}


def default_dump_cache_dir() -> str:
    """Where downloaded CMaNGOS dumps are kept (gitignored)."""
    return os.path.join(root, "data", "cache")


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def download_dump(cache_dir: str | None = None, force: bool = False) -> str:
    """Download and verify the pinned CMaNGOS WotLK world dump.

    Returns the path to the cached ``.sql.gz`` file.  The checksum is checked
    every time, so a partial or tampered download can never be imported.
    """
    cache_dir = cache_dir or default_dump_cache_dir()
    os.makedirs(cache_dir, exist_ok=True)
    name = f"WoTLKDB-{CMANGOS_COMMIT[:12]}.sql.gz"
    target = os.path.join(cache_dir, name)

    if os.path.isfile(target) and not force:
        if (os.path.getsize(target) == CMANGOS_DUMP_SIZE
                and _sha256(target) == CMANGOS_DUMP_SHA256):
            print(f"using cached CMaNGOS dump {target}")
            return target
        print(f"discarding cached dump with a bad checksum: {target}")
        os.unlink(target)

    url = ("https://raw.githubusercontent.com/"
           f"{CMANGOS_REPO}/{CMANGOS_COMMIT}/{CMANGOS_DUMP_FILE}")
    print(f"downloading {url}")
    partial = target + ".part"
    try:
        request = urllib.request.Request(
            url, headers={"User-Agent": "ManaWoW-import/1.0"})
        with urllib.request.urlopen(request, timeout=120) as response, \
                open(partial, "wb") as handle:
            downloaded = 0
            next_report = 4 * 1024 * 1024
            while True:
                block = response.read(256 * 1024)
                if not block:
                    break
                handle.write(block)
                downloaded += len(block)
                if downloaded >= next_report:
                    print(f"  {downloaded / 1_048_576:.1f} MiB")
                    next_report += 4 * 1024 * 1024
        size = os.path.getsize(partial)
        if size != CMANGOS_DUMP_SIZE:
            raise RuntimeError(
                f"downloaded dump has {size} bytes, expected"
                f" {CMANGOS_DUMP_SIZE}")
        digest = _sha256(partial)
        if digest != CMANGOS_DUMP_SHA256:
            raise RuntimeError(
                "downloaded dump failed its SHA-256 check:\n"
                f"  expected {CMANGOS_DUMP_SHA256}\n"
                f"  actual   {digest}")
        os.replace(partial, target)
    except (urllib.error.URLError, TimeoutError, RuntimeError) as exc:
        try:
            os.unlink(partial)
        except OSError:
            pass
        raise SystemExit(
            f"could not download the CMaNGOS dump: {exc}\n"
            "Download it manually and pass --dump PATH to import offline."
        ) from exc
    print(f"verified {CMANGOS_DUMP_SHA256[:16]}... ({CMANGOS_DUMP_SIZE:,} bytes)")
    return target


# Menu-option text that CMaNGOS stores as a client global-string token instead
# of a literal.  These tokens mostly live in the default menu 0; translating
# them keeps the few real menus that use them readable in the client.
OPTION_TEXT_TOKENS = {
    "GOSSIP_OPTION_QUESTGIVER": "I have a quest for you.",
    "GOSSIP_OPTION_SPIRITHEALER": "Return me to life.",
    "GOSSIP_OPTION_SPIRITGUIDE": "I need to find my corpse.",
    "GOSSIP_OPTION_BANKER": "I would like to make a deposit.",
    "GOSSIP_OPTION_BATTLEFIELD": "I would like to enter a battleground.",
    "GOSSIP_OPTION_AUCTIONEER": "I would like to browse your auctions.",
    "GOSSIP_OPTION_ARMORER": "I would like to repair my equipment.",
    "GOSSIP_OPTION_TABARDVENDOR": "I would like to buy a tabard.",
    "GOSSIP_OPTION_STABLEPET": "I would like to stable my pet.",
    "GOSSIP_OPTION_BOT": "Bot commands.",
}

# Blizzard's world database also ships the content their tools need: invisible
# stalkers, mining/fire/"bunny" helpers, quest-effect triggers, camera shakers,
# target dummies and "[DND]" test props.  They are real ``creature`` rows but not
# creatures a player is meant to see.  Rendering them is what looked like random
# invisible units and, for the "[DND] TAR Pedestal" set, a Karazhan doodad model
# standing in the starting zones.  Every name below was checked against the whole
# dump: none of them has a gossip menu and none is a vendor, trainer or quest
# giver.  ``^old\b`` is deliberately *not* in the list, it would delete real
# quest-givers such as "Old Man Heming" and "Old Orok".
DEV_CONTENT_RE = re.compile(
    r"\[DND\]|\[UNUSED\]|\bbunny\b|\btrigger\b|\binvisible\b|\bwaypoint\b|\bdummy\b"
    r"|\bvfx\b|\bvisual\b|\bdoodad\b|\bmarker\b|\bcamera\b|\bteleporter\b|\btarget\b",
    re.IGNORECASE,
)


def is_player_visible(name) -> int:
    """Return 0 for developer/tooling creatures that should never be spawned."""
    return 0 if DEV_CONTENT_RE.search(name or "") else 1


# SQLite stores integers as signed 64-bit values.  Several CMaNGOS spell columns
# (SpellFamilyFlags, AttributesEx*) are unsigned bitmasks that can exceed that
# range, so wrap them into the signed range instead of aborting the import.
_SQLITE_INT_MAX = 9223372036854775807
_SQLITE_INT_MIN = -9223372036854775808


def _sqlite_int(value) -> int:
    """Coerce a dump value to an integer SQLite can store."""
    if value is None:
        return 0
    text = str(value).strip()
    if not text:
        return 0
    try:
        number = int(text)
    except (TypeError, ValueError):
        try:
            number = int(float(text))
        except (TypeError, ValueError):
            return 0
    if number > _SQLITE_INT_MAX or number < _SQLITE_INT_MIN:
        number &= 0xFFFFFFFFFFFFFFFF
        if number > _SQLITE_INT_MAX:
            number -= 0x10000000000000000
    return number


def _sqlite_float(value) -> float:
    """Coerce a dump value to a float, defaulting to 0.0."""
    if value is None:
        return 0.0
    text = str(value).strip()
    if not text:
        return 0.0
    try:
        return float(text)
    except (TypeError, ValueError):
        return 0.0


# Creature class -> UNIT_FIELD_BYTES_0 power type.  Warriors use rage, rogues
# and druids (cat form) use energy, death knights use runes; everything else
# uses mana.
_POWER_TYPE_BY_CLASS = {
    1: 1,   # warrior -> rage
    4: 3,   # rogue -> energy
    6: 6,   # death knight -> runes
}

TEMPLATE_COLUMNS = (
    "entry", "name", "subname", "cursor_name", "gossip_menu_id",
    "min_level", "max_level", "faction", "npc_flags", "unit_flags",
    "unit_flags2", "unit_class", "unit_gender", "unit_power_type", "scale",
    "type", "family", "classification", "display_id1", "display_id2",
    "display_id3", "display_id4", "hp_multiplier", "energy_multiplier",
    "leader", "movement_info_id", "movement_type", "base_health", "flags", "visible",
    "kill_credit1", "kill_credit2", "quest_item1", "quest_item2", "quest_item3",
    "quest_item4", "quest_item5", "quest_item6", "loot_id",
    "min_loot_gold", "max_loot_gold",
    # Combat / AI data the creature AI needs at runtime.
    "spell_list_id", "ai_name", "aggro_radius", "chase_distance",
    "speed_walk", "speed_run", "min_damage", "max_damage",
    "attack_power", "ranged_attack_power", "armor",
    "melee_attack_speed", "ranged_attack_speed", "crit_chance",
    # Trainer selection (CMaNGOS creature_template Trainer* columns).
    "trainer_type", "trainer_spell", "trainer_class", "trainer_race",
    "trainer_template_id",
)

SPAWN_COLUMNS = ("guid", "entry", "map", "zone", "x", "y", "z", "o",
                 "display_id", "spawn_time", "movement_type", "spawndist")

# Spell template columns as named in the CMaNGOS ``spell_template`` table.
SPELL_TEMPLATE_COLUMNS = (
    "Id", "Category", "Dispel", "Mechanic", "Attributes", "AttributesEx", "AttributesEx2",
    "AttributesEx3", "AttributesEx4", "AttributesEx5", "AttributesEx6", "AttributesEx7",
    "Stances", "Stances2", "StancesNot", "StancesNot2", "Targets", "TargetCreatureType",
    "RequiresSpellFocus", "FacingCasterFlags", "CasterAuraState", "TargetAuraState",
    "CasterAuraStateNot", "TargetAuraStateNot", "CasterAuraSpell", "TargetAuraSpell",
    "ExcludeCasterAuraSpell", "ExcludeTargetAuraSpell", "CastingTimeIndex", "RecoveryTime",
    "CategoryRecoveryTime", "InterruptFlags", "AuraInterruptFlags", "ChannelInterruptFlags",
    "ProcFlags", "ProcChance", "ProcCharges", "MaxLevel", "BaseLevel", "SpellLevel",
    "DurationIndex", "PowerType", "ManaCost", "ManaCostPerlevel", "ManaPerSecond",
    "ManaPerSecondPerLevel", "RangeIndex", "Speed", "ModalNextSpell", "StackAmount",
    "Totem1", "Totem2", "Reagent1", "Reagent2", "Reagent3", "Reagent4", "Reagent5",
    "Reagent6", "Reagent7", "Reagent8", "ReagentCount1", "ReagentCount2", "ReagentCount3",
    "ReagentCount4", "ReagentCount5", "ReagentCount6", "ReagentCount7", "ReagentCount8",
    "EquippedItemClass", "EquippedItemSubClassMask", "EquippedItemInventoryTypeMask",
    "Effect1", "Effect2", "Effect3", "EffectDieSides1", "EffectDieSides2", "EffectDieSides3",
    "EffectRealPointsPerLevel1", "EffectRealPointsPerLevel2", "EffectRealPointsPerLevel3",
    "EffectBasePoints1", "EffectBasePoints2", "EffectBasePoints3", "EffectMechanic1",
    "EffectMechanic2", "EffectMechanic3", "EffectImplicitTargetA1", "EffectImplicitTargetA2",
    "EffectImplicitTargetA3", "EffectImplicitTargetB1", "EffectImplicitTargetB2",
    "EffectImplicitTargetB3", "EffectRadiusIndex1", "EffectRadiusIndex2", "EffectRadiusIndex3",
    "EffectApplyAuraName1", "EffectApplyAuraName2", "EffectApplyAuraName3", "EffectAmplitude1",
    "EffectAmplitude2", "EffectAmplitude3", "EffectMultipleValue1", "EffectMultipleValue2",
    "EffectMultipleValue3", "EffectChainTarget1", "EffectChainTarget2", "EffectChainTarget3",
    "EffectItemType1", "EffectItemType2", "EffectItemType3", "EffectMiscValue1",
    "EffectMiscValue2", "EffectMiscValue3", "EffectMiscValueB1", "EffectMiscValueB2",
    "EffectMiscValueB3", "EffectTriggerSpell1", "EffectTriggerSpell2", "EffectTriggerSpell3",
    "EffectPointsPerComboPoint1", "EffectPointsPerComboPoint2", "EffectPointsPerComboPoint3",
    "EffectSpellClassMask1_1", "EffectSpellClassMask1_2", "EffectSpellClassMask1_3",
    "EffectSpellClassMask2_1", "EffectSpellClassMask2_2", "EffectSpellClassMask2_3",
    "EffectSpellClassMask3_1", "EffectSpellClassMask3_2", "EffectSpellClassMask3_3",
    "SpellVisual", "SpellVisual2", "SpellIconID", "ActiveIconID", "SpellPriority", "SpellName",
    "Rank1", "Rank2", "Rank3", "Rank4", "Rank5", "Rank6", "Rank7", "Rank8", "Rank9",
    "Rank10", "Rank11", "Rank12", "Rank13", "Rank14", "Rank15", "Rank16",
    "ManaCostPercentage", "StartRecoveryCategory", "StartRecoveryTime", "MaxTargetLevel",
    "SpellFamilyName", "SpellFamilyFlags", "SpellFamilyFlags2", "MaxAffectedTargets",
    "DmgClass", "PreventionType", "StanceBarOrder", "DmgMultiplier1", "DmgMultiplier2",
    "DmgMultiplier3", "MinFactionId", "MinReputation", "RequiredAuraVision",
    "TotemCategory1", "TotemCategory2", "AreaId", "SchoolMask", "RuneCostID", "SpellMissileID",
    "PowerDisplayId", "EffectBonusCoefficient1", "EffectBonusCoefficient2",
    "EffectBonusCoefficient3", "EffectBonusCoefficientFromAP1",
    "EffectBonusCoefficientFromAP2", "EffectBonusCoefficientFromAP3",
    "SpellDescriptionVariableID", "SpellDifficultyId", "IsServerSide", "AttributesServerside",
)


def _snake_case(name: str) -> str:
    """Convert CMaNGOS CamelCase to the server's lower_snake_case."""
    name = re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", name)
    name = re.sub(r"(?<=[A-Z])([A-Z][a-z])", r"_\1", name)
    return name.lower()


# Column names that are not plain snake_case conversions.
_SPELL_COLUMN_OVERRIDES = {
    "Id": "id",
    "Dispel": "dispel_type",
    "SpellName": "name",
    "ManaCostPerlevel": "mana_cost_per_level",
    "SpellIconID": "spell_icon_id",
    "ActiveIconID": "active_icon_id",
    "SpellMissileID": "spell_missile_id",
    "RuneCostID": "rune_cost_id",
    "SpellDescriptionVariableID": "spell_description_variable_id",
    "EquippedItemSubClassMask": "equipped_item_subclass_mask",
}

# (SQLite column, dump column) pairs.  Columns the server schema does not
# declare are skipped at insert time by _insert_mapped().
SPELL_TEMPLATE_MAP = tuple(
    (_SPELL_COLUMN_OVERRIDES.get(dump_col) or _snake_case(dump_col), dump_col)
    for dump_col in SPELL_TEMPLATE_COLUMNS
) + (
    # The schema keeps both the display name and the base rank text.
    ("spell_name", "SpellName"),
    ("rank", "Rank1"),
)

# SQLite columns in spell_templates that hold text / floating point values.
SPELL_TEXT_SQLITE_COLUMNS = frozenset(
    ("name", "spell_name", "rank") + tuple(f"rank{i}" for i in range(1, 17))
)
SPELL_FLOAT_SQLITE_COLUMNS = frozenset((
    "speed",
    "effect_real_points_per_level1", "effect_real_points_per_level2",
    "effect_real_points_per_level3",
    "effect_multiple_value1", "effect_multiple_value2", "effect_multiple_value3",
    "effect_points_per_combo_point1", "effect_points_per_combo_point2",
    "effect_points_per_combo_point3",
    "dmg_multiplier1", "dmg_multiplier2", "dmg_multiplier3",
    "effect_bonus_coefficient1", "effect_bonus_coefficient2",
    "effect_bonus_coefficient3",
    "effect_bonus_coefficient_from_ap1", "effect_bonus_coefficient_from_ap2",
    "effect_bonus_coefficient_from_ap3",
))

CREATURE_TEMPLATE_SPELLS_MAP = (
    ("entry", "entry"), ("set_id", "setId"),
    ("spell1", "spell1"), ("spell2", "spell2"), ("spell3", "spell3"),
    ("spell4", "spell4"), ("spell5", "spell5"), ("spell6", "spell6"),
    ("spell7", "spell7"), ("spell8", "spell8"), ("spell9", "spell9"),
    ("spell10", "spell10"),
)

CREATURE_SPELL_LIST_MAP = (
    ("id", "Id"), ("position", "Position"), ("spell_id", "SpellId"),
    ("flags", "Flags"), ("combat_condition", "CombatCondition"),
    ("target_id", "TargetId"), ("script_id", "ScriptId"),
    ("availability", "Availability"), ("probability", "Probability"),
    ("initial_min", "InitialMin"), ("initial_max", "InitialMax"),
    ("repeat_min", "RepeatMin"), ("repeat_max", "RepeatMax"),
    ("comments", "Comments"),
)

CREATURE_SPELL_LIST_ENTRY_MAP = (
    ("id", "Id"), ("name", "Name"),
    ("chance_support_action", "ChanceSupportAction"),
    ("chance_ranged_attack", "ChanceRangedAttack"),
)

CREATURE_SPELL_TARGETING_MAP = (
    ("id", "Id"), ("type", "Type"), ("param1", "Param1"),
    ("param2", "Param2"), ("param3", "Param3"),
    ("unit_condition", "UnitCondition"), ("comments", "Comments"),
)

CREATURE_MODEL_INFO_MAP = (
    ("modelid", "modelid"), ("bounding_radius", "bounding_radius"),
    ("combat_reach", "combat_reach"), ("speed_walk", "SpeedWalk"),
    ("speed_run", "SpeedRun"), ("gender", "gender"),
    ("modelid_other_gender", "modelid_other_gender"),
    ("modelid_alternative", "modelid_alternative"),
)

CREATURE_CLASSLEVELSTATS_MAP = (
    ("level", "Level"), ("class", "Class"),
    ("base_health_exp0", "BaseHealthExp0"),
    ("base_health_exp1", "BaseHealthExp1"),
    ("base_health_exp2", "BaseHealthExp2"),
    ("base_mana", "BaseMana"),
    ("base_damage_exp0", "BaseDamageExp0"),
    ("base_damage_exp1", "BaseDamageExp1"),
    ("base_damage_exp2", "BaseDamageExp2"),
    ("base_melee_attack_power", "BaseMeleeAttackPower"),
    ("base_ranged_attack_power", "BaseRangedAttackPower"),
    ("base_armor", "BaseArmor"),
    ("strength", "Strength"), ("agility", "Agility"),
    ("stamina", "Stamina"), ("intellect", "Intellect"),
    ("spirit", "Spirit"),
)
CREATURE_CLASSLEVELSTATS_FLOATS = frozenset(
    ("base_damage_exp0", "base_damage_exp1", "base_damage_exp2")
)

PLAYER_CLASSLEVELSTATS_MAP = (
    ("class", "class"),
    ("level", "level"),
    ("basehp", "basehp"),
    ("basemana", "basemana"),
)

PLAYER_LEVELSTATS_MAP = (
    ("race", "race"),
    ("class", "class"),
    ("level", "level"),
    ("str", "str"),
    ("agi", "agi"),
    ("sta", "sta"),
    ("inte", "inte"),
    ("spi", "spi"),
)

CREATURE_LOOT_TEMPLATE_MAP = (
    ("entry", "entry"), ("item", "item"),
    ("chance_or_quest_chance", "ChanceOrQuestChance"),
    ("group_id", "groupid"), ("mincount_or_ref", "mincountOrRef"),
    ("maxcount", "maxcount"), ("condition_id", "condition_id"),
    ("comments", "comments"),
)

REFERENCE_LOOT_TEMPLATE_MAP = CREATURE_LOOT_TEMPLATE_MAP
GAMEOBJECT_LOOT_TEMPLATE_MAP = CREATURE_LOOT_TEMPLATE_MAP
# ``ChanceOrQuestChance`` is a float in the dump (0.5, 6.4011...).  Storing it
# as an integer turned every sub-1% drop into "never" (or, inside a group,
# into "equal chance").
LOOT_FLOAT_COLUMNS = frozenset(("chance_or_quest_chance",))
LOOT_TEXT_COLUMNS = frozenset(("comments",))
LOOT_TABLES = (
    ("creature_loot_template", CREATURE_LOOT_TEMPLATE_MAP),
    ("reference_loot_template", REFERENCE_LOOT_TEMPLATE_MAP),
    ("gameobject_loot_template", GAMEOBJECT_LOOT_TEMPLATE_MAP),
)


def insert_loot_table(con, table: str, raw_rows) -> int:
    """Replace one ``*_loot_template`` table with the dump rows."""
    pairs = dict(LOOT_TABLES)[table]
    con.execute(f"DELETE FROM {table}")
    return _insert_mapped(con, table, pairs, raw_rows,
                          float_columns=LOOT_FLOAT_COLUMNS,
                          text_columns=LOOT_TEXT_COLUMNS)


def import_loot(dump_path: str, db_path: str) -> dict[str, int]:
    """``--loot-only``: re-import every loot table (fixes truncated chances)."""
    import sqlite3

    from src.world import gameobject
    from src.world.creature import init_creature_db

    started = time.time()
    text = wotlk_dump.read_dump(dump_path)
    raw = {table: wotlk_dump.rows(text, table)[1] for table, _ in LOOT_TABLES}
    del text
    init_creature_db(db_path)
    con = sqlite3.connect(db_path)
    try:
        con.executescript(gameobject.CREATE_GAMEOBJECT_SQL)
        counts = {table: insert_loot_table(con, table, raw[table]) for table, _ in LOOT_TABLES}
        con.commit()
    finally:
        con.close()
    print("imported " + ", ".join(f"{n:,} {t} rows" for t, n in counts.items())
          + f" in {time.time() - started:.1f}s")
    return counts

CREATURE_EQUIP_TEMPLATE_MAP = (
    ("entry", "entry"), ("equipentry1", "equipentry1"),
    ("equipentry2", "equipentry2"), ("equipentry3", "equipentry3"),
)

CREATURE_IMMUNITIES_MAP = (
    ("entry", "Entry"), ("set_id", "SetId"),
    ("type", "Type"), ("value", "Value"),
)

CREATURE_COOLDOWNS_MAP = (
    ("entry", "Entry"), ("spell_id", "SpellId"),
    ("cooldown_min", "CooldownMin"), ("cooldown_max", "CooldownMax"),
)

SPELL_CONE_MAP = (("id", "Id"), ("cone_degrees", "ConeDegrees"))

SPELL_TARGET_POSITION_MAP = (
    ("id", "id"), ("target_map", "target_map"),
    ("target_position_x", "target_position_x"),
    ("target_position_y", "target_position_y"),
    ("target_position_z", "target_position_z"),
    ("target_orientation", "target_orientation"),
)

PLAYERCREATEINFO_SPELL_MAP = (
    ("race", "race"), ("class", "class"),
    ("spell", "Spell"), ("note", "Note"),
)

PLAYERCREATEINFO_ACTION_MAP = (
    ("race", "race"), ("class", "class"), ("button", "button"),
    ("action", "action"), ("type", "type"),
)

TRAINER_MAP = (
    ("entry", "entry"), ("spell", "spell"), ("spellcost", "spellcost"),
    ("reqskill", "reqskill"), ("reqskillvalue", "reqskillvalue"),
    ("reqlevel", "reqlevel"), ("reqability1", "ReqAbility1"),
    ("reqability2", "ReqAbility2"), ("reqability3", "ReqAbility3"),
    ("condition_id", "condition_id"),
)
TRAINER_TEMPLATE_MAP = TRAINER_MAP
TRAINER_GREETING_MAP = (("entry", "Entry"), ("text", "Text"))


def read_rune_cost_dbc(path: str) -> list[tuple[int, int, int, int, int]]:
    """Read ``SpellRuneCost.dbc`` (WDBC) into ``(id, blood, unholy, frost, rp)``.

    The 3.3.5a file has five ``uint32`` fields per record: ``Id`` and the blood,
    unholy and frost rune costs, followed by the runic power gain.
    """
    import struct

    with open(path, "rb") as handle:
        data = handle.read()
    magic, count, field_count, record_size, _string_size = struct.unpack(
        "<4sIIII", data[:20]
    )
    if magic != b"WDBC" or field_count != 5:
        raise ValueError(f"{path} is not a 3.3.5a SpellRuneCost.dbc")
    rows = []
    for index in range(count):
        offset = 20 + index * record_size
        fields = struct.unpack("<5I", data[offset:offset + record_size])
        rows.append(tuple(int(value) for value in fields))
    return rows


def read_spell_duration_dbc(path: str) -> list[tuple[int, int, int, int]]:
    """Read ``SpellDuration.dbc`` (WDBC) into ``(id, duration, per_level, max)``.

    The 3.3.5a file has four ``int32`` fields per record: ``Id``, the base
    duration in milliseconds, the per-level part and the maximum duration.  A
    negative base (usually ``-1``) means "until cancelled".
    """
    import struct

    with open(path, "rb") as handle:
        data = handle.read()
    magic, count, field_count, record_size, _string_size = struct.unpack(
        "<4sIIII", data[:20]
    )
    if magic != b"WDBC" or field_count != 4:
        raise ValueError(f"{path} is not a 3.3.5a SpellDuration.dbc")
    rows = []
    for index in range(count):
        offset = 20 + index * record_size
        fields = struct.unpack("<4i", data[offset:offset + record_size])
        rows.append(tuple(int(value) for value in fields))
    return rows

# ``item_template`` -> ``item_templates``.  Loot and equipment are useless
# without real names, icons and weapon damage, so the whole table is imported;
# the hand-written starter rows in character_db are re-seeded afterwards.
# Column names that are not plain CamelCase -> snake_case conversions:
#   name -> name1 (the server keeps the four locale slots), displayid ->
#   display_id, Flags/Flags2 -> flags1/flags2, armor -> resistance_armor,
#   *_res -> resistance_*, sheath -> sheath_type, itemset -> item_set,
#   spellid_N -> spell_idN, spellcategorycooldown_N -> spell_category_cooldownN.
ITEM_TEMPLATE_OVERRIDES = {
    "name": "name1",
    "displayid": "display_id",
    "Flags": "flags1",
    "Flags2": "flags2",
    "requiredspell": "required_spell",
    "requiredhonorrank": "required_honor_rank",
    "maxcount": "max_count",
    "armor": "resistance_armor",
    "holy_res": "resistance_holy",
    "fire_res": "resistance_fire",
    "nature_res": "resistance_nature",
    "frost_res": "resistance_frost",
    "shadow_res": "resistance_shadow",
    "arcane_res": "resistance_arcane",
    "startquest": "start_quest",
    "lockid": "lock_id",
    "sheath": "sheath_type",
    "itemset": "item_set",
}
ITEM_TEMPLATE_FLOATS = frozenset((
    "damage_min1", "damage_max1", "damage_min2", "damage_max2",
    "ranged_mod_range", "armor_damage_modifier",
))
ITEM_TEMPLATE_TEXTS = frozenset(("name1", "description"))


def _item_template_column(dump_col: str) -> str:
    """Map one CMaNGOS ``item_template`` column onto the server's schema."""
    if dump_col in ITEM_TEMPLATE_OVERRIDES:
        return ITEM_TEMPLATE_OVERRIDES[dump_col]
    match = re.fullmatch(r"dmg_(min|max|type)(\d)", dump_col)
    if match:
        return f"damage_{match.group(1)}{match.group(2)}"
    match = re.fullmatch(
        r"spell(id|trigger|charges|cooldown|category|categorycooldown)_(\d)",
        dump_col,
    )
    if match:
        words = {
            "id": "spell_id", "trigger": "spell_trigger",
            "charges": "spell_charges", "cooldown": "spell_cooldown",
            "category": "spell_category",
            "categorycooldown": "spell_category_cooldown",
        }
        return words[match.group(1)] + match.group(2)
    match = re.fullmatch(r"spellppmRate_(\d)", dump_col)
    if match:
        return f"spell_ppm_rate{match.group(1)}"
    return _snake_case(dump_col)


def _item_template_map(dump_columns) -> tuple:
    """Build the (sqlite, dump) pairs for every dump column we can store.

    Columns the schema does not know (``unk0``, ``ScriptName``, ``FoodType``,
    the ``minMoneyLoot`` pair, ...) are dropped; ``_insert_mapped`` filters the
    result against the live table anyway.
    """
    return tuple((_item_template_column(col), col) for col in dump_columns)

# Spell tables owned by the worldserver schema.  They are recreated from
# src/world/spell_tables.sql on every import so schema changes take effect.
SPELL_TABLES = (
    "spell_templates", "creature_template_spells", "creature_spell_list",
    "creature_spell_list_entry", "creature_spell_targeting",
    "creature_model_info", "creature_template_classlevelstats",
    "creature_loot_template", "creature_equip_template",
    "creature_immunities", "creature_cooldowns", "spell_cone",
    "spell_target_position", "spell_rune_cost", "spell_duration",
    "playercreateinfo_spell", "playercreateinfo_action",
)


def _insert_rune_costs(con, rows) -> int:
    """Fill ``spell_rune_cost`` from ``SpellRuneCost.dbc`` records."""
    con.executemany(
        "INSERT OR REPLACE INTO spell_rune_cost("
        "id, blood, unholy, frost, runic_power) VALUES(?,?,?,?,?)",
        rows,
    )
    return len(rows)


def _insert_spell_durations(con, rows) -> int:
    """Fill ``spell_duration`` from ``SpellDuration.dbc`` records."""
    con.executemany(
        "INSERT OR REPLACE INTO spell_duration("
        "id, duration, duration_per_level, max_duration) VALUES(?,?,?,?)",
        rows,
    )
    # The SPIRIT_HEALER activation casts Resurrection Sickness (15007), whose
    # SpellDuration.dbc row 427 is not part of the SQL dump.  Seed the known
    # ten-minute duration even when no DBC was supplied.
    con.execute(
        "INSERT OR IGNORE INTO spell_duration(id, duration, duration_per_level,"
        " max_duration) VALUES(427, 600000, 0, 600000)")
    return len(rows)


def build_graveyard_rows(safe_rows, zone_rows):
    """Return ``(locations, links)`` tuples for the two graveyard tables."""
    locations = []
    for raw in safe_rows:
        gid = _sqlite_int(raw.get("id"))
        if not gid:
            continue
        locations.append((
            gid,
            _sqlite_int(raw.get("map")),
            _sqlite_float(raw.get("x")),
            _sqlite_float(raw.get("y")),
            _sqlite_float(raw.get("z")),
            _sqlite_float(raw.get("o")),
            _text_or_empty(raw.get("name")),
        ))
    links = []
    for raw in zone_rows:
        gid = _sqlite_int(raw.get("id"))
        ghost_loc = _sqlite_int(raw.get("ghost_loc"))
        if not gid or not ghost_loc:
            continue
        links.append((
            gid,
            ghost_loc,
            _sqlite_int(raw.get("link_kind")),
            _sqlite_int(raw.get("faction")),
        ))
    return locations, links


def insert_graveyard_rows(con, safe_rows, zone_rows) -> dict[str, int]:
    from src.world import graveyard

    graveyard.ensure_graveyard_schema(con)
    locations, links = build_graveyard_rows(safe_rows, zone_rows)
    con.execute("DELETE FROM graveyard_locations")
    con.execute("DELETE FROM graveyard_zones")
    con.executemany(
        "INSERT OR REPLACE INTO graveyard_locations("
        "id, map, x, y, z, o, name) VALUES(?,?,?,?,?,?,?)",
        locations,
    )
    con.executemany(
        "INSERT OR REPLACE INTO graveyard_zones("
        "id, ghost_loc, link_kind, faction) VALUES(?,?,?,?)",
        links,
    )
    return {"graveyard_locations": len(locations),
            "graveyard_zones": len(links)}


def _insert_mapped(con, table, pairs, raw_rows, float_columns=frozenset(),
                   text_columns=frozenset()) -> int:
    """Insert dump rows into ``table`` using (sqlite_column, dump_column) pairs."""
    present = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
    pairs = [(sqlite_col, dump_col) for sqlite_col, dump_col in pairs
             if sqlite_col in present]
    if not pairs:
        return 0
    columns = list(dict.fromkeys(sqlite_col for sqlite_col, _ in pairs))
    source = {sqlite_col: dump_col for sqlite_col, dump_col in pairs}
    sql = (f"INSERT OR REPLACE INTO {table}({', '.join(columns)}) "
           f"VALUES({', '.join('?' for _ in columns)})")
    rows = []
    count = 0
    for raw in raw_rows:
        values = []
        for column in columns:
            value = raw.get(source[column])
            if column in text_columns:
                values.append(_text_or_empty(value))
            elif column in float_columns:
                values.append(_sqlite_float(value))
            else:
                values.append(_sqlite_int(value))
        rows.append(tuple(values))
        count += 1
        if len(rows) >= 2000:
            con.executemany(sql, rows)
            rows.clear()
    if rows:
        con.executemany(sql, rows)
    return count


def _text_or_empty(value) -> str:
    return "" if value is None else str(value)


def _choose_menu_rows(menus: list[dict]) -> dict[int, dict]:
    """Pick one row per menu id (conditions are not simulated)."""
    chosen: dict[int, dict] = {}
    for row in menus:
        menu_id = int(row.get("entry") or 0)
        if not menu_id:
            continue
        candidate_score = (
            0 if int(row.get("condition_id") or 0) == 0 else 1,
            int(row.get("text_id") or 0),
        )
        current = chosen.get(menu_id)
        if current is None or candidate_score < current[0]:
            chosen[menu_id] = (candidate_score, row)
    return {menu_id: row for menu_id, (_, row) in chosen.items()}


def _choose_options(options: list[dict]) -> dict[tuple[int, int], dict]:
    """Pick one row per ``(menu, option index)``, preferring unconditional rows."""
    chosen: dict[tuple[int, int], tuple[tuple[int, int], dict]] = {}
    for row in options:
        key = (int(row.get("menu_id") or 0), int(row.get("id") or 0))
        if key[0] <= 0:
            continue
        score = (
            0 if int(row.get("condition_id") or 0) == 0 else 1,
            int(row.get("action_menu_id") or 0),
        )
        current = chosen.get(key)
        if current is None or score < current[0]:
            chosen[key] = (score, row)
    return {key: row for key, (_, row) in chosen.items()}


def _normalise_option_text(row: dict) -> str:
    text = _text_or_empty(row.get("option_text")).strip()
    return OPTION_TEXT_TOKENS.get(text, text)


def _choose_npc_text(row: dict) -> tuple[str, str, int, int, list[tuple[int, int]]]:
    """Return the first populated text variant of an ``npc_text`` row.

    CMaNGOS stores eight independent male/female variants with a probability
    and three emote pairs each.  The experimental server only has room for one
    variant, so the first non-empty one is used; probability is left at 1.0
    because it is a relative weight and the seven unused slots are zero.
    """
    for index in range(8):
        male = _text_or_empty(row.get(f"text{index}_0"))
        female = _text_or_empty(row.get(f"text{index}_1"))
        if not male and not female:
            continue
        emotes = []
        for pair in range(3):
            delay = int(row.get(f"em{index}_{pair * 2}") or 0)
            emote = int(row.get(f"em{index}_{pair * 2 + 1}") or 0)
            emotes.append((delay, emote))
        return (
            male or female,
            female or male,
            int(row.get(f"lang{index}") or 0),
            1,
            emotes,
        )
    return "", "", 0, 1, [(0, 0), (0, 0), (0, 0)]


def build_npc_text_rows(raw_npc_text, raw_npc_text_broadcast=(),
                        raw_broadcast_text=()) -> list[tuple]:
    """Rows for the ``npc_text`` table from both CMaNGOS text sources.

    Most gossip texts live in ``npc_text``, but newer CMaNGOS dumps moved
    some (e.g. 7778, Ariena Stormfeather's flight master greeting) to
    ``npc_text_broadcast_text``, which only points at ``broadcast_text``
    ids.  An id found in ``npc_text`` wins; for the others the first variant
    whose broadcast text is non-empty is used.
    """
    rows: list[tuple] = []
    seen: set[int] = set()
    for row in raw_npc_text:
        text_id = int(row.get("ID") or 0)
        if not text_id:
            continue
        male, female, language, probability, emotes = _choose_npc_text(row)
        if not male and not female:
            continue
        seen.add(text_id)
        rows.append((
            text_id, male, female, language, probability,
            emotes[0][1], emotes[0][0],
            emotes[1][1], emotes[1][0],
            emotes[2][1], emotes[2][0],
        ))

    broadcast = {int(row.get("Id") or 0): row for row in raw_broadcast_text}
    for row in raw_npc_text_broadcast:
        text_id = int(row.get("Id") or 0)
        if not text_id or text_id in seen:
            continue
        for index in range(8):
            text = broadcast.get(int(row.get(f"BroadcastTextId{index}") or 0))
            if text is None:
                continue
            male = _text_or_empty(text.get("Text"))
            female = _text_or_empty(text.get("Text1"))
            if not male and not female:
                continue
            seen.add(text_id)
            rows.append((
                text_id, male or female, female or male,
                int(text.get("LanguageID") or 0), 1,
                int(text.get("EmoteID1") or 0), int(text.get("EmoteDelay1") or 0),
                int(text.get("EmoteID2") or 0), int(text.get("EmoteDelay2") or 0),
                int(text.get("EmoteID3") or 0), int(text.get("EmoteDelay3") or 0),
            ))
            break
    return rows


NPC_TEXT_INSERT_SQL = (
    "INSERT OR REPLACE INTO npc_text("
    "id, text, female_text, language, probability, emote1, emote_delay1, "
    "emote2, emote_delay2, emote3, emote_delay3) "
    "VALUES(?,?,?,?,?,?,?,?,?,?,?)"
)


def import_npc_text(dump_path: str, db_path: str) -> int:
    """``--npc-text-only``: refresh the gossip texts of an existing database."""
    import sqlite3

    text = wotlk_dump.read_dump(dump_path)
    rows = build_npc_text_rows(
        wotlk_dump.rows(text, "npc_text")[1],
        wotlk_dump.rows(text, "npc_text_broadcast_text")[1],
        wotlk_dump.rows(text, "broadcast_text")[1],
    )
    del text
    con = sqlite3.connect(db_path)
    try:
        con.execute("DELETE FROM npc_text")
        con.executemany(NPC_TEXT_INSERT_SQL, rows)
        con.commit()
        missing = con.execute(
            "SELECT COUNT(*) FROM gossip_menus g LEFT JOIN npc_text n"
            " ON n.id = g.text_id WHERE g.text_id <> 0 AND n.id IS NULL"
        ).fetchone()[0]
    finally:
        con.close()
    print(f"npc_text: {len(rows):,} texts; gossip menus without text: {missing}")
    return len(rows)


def _template_row(template: dict) -> tuple:
    entry = int(template["Entry"])
    unit_class = int(template.get("UnitClass") or 1)
    power_type = _POWER_TYPE_BY_CLASS.get(unit_class, 0)
    scale = float(template.get("Scale") or 1.0)
    health = max(1, int(template.get("MinLevelHealth") or 1))
    return (
        entry,
        _text_or_empty(template.get("Name")),
        _text_or_empty(template.get("SubName")),
        _text_or_empty(template.get("IconName")),
        int(template.get("GossipMenuId") or 0),
        max(1, int(template.get("MinLevel") or 1)),
        max(1, int(template.get("MaxLevel") or 1)),
        int(template.get("Faction") or 0),
        int(template.get("NpcFlags") or 0),
        int(template.get("UnitFlags") or 0),
        int(template.get("UnitFlags2") or 0),
        unit_class,
        0,
        power_type,
        max(0.01, scale),
        int(template.get("CreatureType") or 0),
        int(template.get("Family") or 0),
        int(template.get("Rank") or 0),
        int(template.get("DisplayId1") or 0),
        int(template.get("DisplayId2") or 0),
        int(template.get("DisplayId3") or 0),
        int(template.get("DisplayId4") or 0),
        float(template.get("HealthMultiplier") or 1.0),
        float(template.get("PowerMultiplier") or 1.0),
        int(template.get("RacialLeader") or 0),
        int(template.get("MovementTemplateId") or 0),
        int(template.get("MovementType") if template.get("MovementType") is not None else -1),
        health,
        int(template.get("CreatureTypeFlags") or 0),
        is_player_visible(template.get("Name")),
        int(template.get("KillCredit1") or 0),
        int(template.get("KillCredit2") or 0),
        int(template.get("QuestItem1") or 0),
        int(template.get("QuestItem2") or 0),
        int(template.get("QuestItem3") or 0),
        int(template.get("QuestItem4") or 0),
        int(template.get("QuestItem5") or 0),
        int(template.get("QuestItem6") or 0),
        int(template.get("LootId") or 0),
        int(template.get("MinLootGold") or 0),
        int(template.get("MaxLootGold") or 0),
        # Combat / AI data.
        int(template.get("SpellList") or 0),
        _text_or_empty(template.get("AIName")),
        float(template.get("Detection") or 20.0),
        float(template.get("Pursuit") or 5000.0) / 100.0,
        float(template.get("SpeedWalk") or 2.5),
        float(template.get("SpeedRun") or 8.0),
        float(template.get("MinMeleeDmg") or 0.0),
        float(template.get("MaxMeleeDmg") or 0.0),
        int(template.get("MeleeAttackPower") or 0),
        int(template.get("RangedAttackPower") or 0),
        int(template.get("Armor") or 0),
        int(template.get("MeleeBaseAttackTime") or 2000),
        int(template.get("RangedBaseAttackTime") or 3000),
        0.0,
        int(template.get("TrainerType") or 0),
        int(template.get("TrainerSpell") or 0),
        int(template.get("TrainerClass") or 0),
        int(template.get("TrainerRace") or 0),
        int(template.get("TrainerTemplateId") or 0),
    )


def build_vendor_rows(raw_vendor, raw_vendor_template, raw_templates) -> list[tuple]:
    """Flatten CMaNGOS vendor data into ``npc_vendor`` rows.

    A creature sells its own ``npc_vendor`` rows plus every row of the shared
    ``npc_vendor_template`` named by ``creature_template.VendorTemplateId``
    (CMaNGOS ``ObjectMgr::LoadVendors``).  Both are stored under the creature
    entry so the server needs a single lookup.  Rows are
    ``(entry, slot, item, maxcount, incrtime, extended_cost, condition_id)``.
    """
    by_template: dict[int, list[dict]] = {}
    for row in raw_vendor_template:
        by_template.setdefault(_sqlite_int(row.get("entry")), []).append(row)

    out: dict[tuple[int, int, int], tuple] = {}

    def add(entry: int, row: dict) -> None:
        item = _sqlite_int(row.get("item"))
        extended_cost = _sqlite_int(row.get("ExtendedCost"))
        key = (entry, item, extended_cost)
        if item <= 0 or key in out:
            return
        out[key] = (
            entry,
            _sqlite_int(row.get("slot")),
            item,
            _sqlite_int(row.get("maxcount")),
            _sqlite_int(row.get("incrtime")),
            extended_cost,
            _sqlite_int(row.get("condition_id")),
        )

    for row in raw_vendor:
        add(_sqlite_int(row.get("entry")), row)
    for template in raw_templates:
        template_id = _sqlite_int(template.get("VendorTemplateId"))
        if template_id:
            entry = _sqlite_int(template.get("Entry"))
            for row in by_template.get(template_id, ()):
                add(entry, row)
    return sorted(out.values())


def insert_vendor_rows(con, rows) -> int:
    """Replace the whole ``npc_vendor`` table with ``rows``."""
    con.execute("DELETE FROM npc_vendor")
    con.executemany(
        "INSERT INTO npc_vendor(entry, slot, item, maxcount, incrtime, "
        "extended_cost, condition_id) VALUES(?,?,?,?,?,?,?)",
        rows,
    )
    return len(rows)


# ``ScriptMapType`` order from CMaNGOS ``ScriptMgrDefines.h``.  Each dump table
# stores rows keyed by ``id``; the interpreter selects them by that id.
SCRIPT_DB_TABLES = {
    "dbscripts_on_quest_end": 0,
    "dbscripts_on_quest_start": 1,
    "dbscripts_on_spell": 2,
    "dbscripts_on_go_use": 3,
    "dbscripts_on_go_template_use": 4,
    "dbscripts_on_event": 5,
    "dbscripts_on_gossip": 6,
    "dbscripts_on_creature_death": 7,
    "dbscripts_on_creature_movement": 8,
    "dbscripts_on_relay": 9,
}

_DBSCRIPT_COLUMNS = (
    "script_type", "id", "step", "delay", "priority", "command",
    "datalong", "datalong2", "datalong3", "buddy_entry", "search_radius",
    "data_flags", "dataint", "dataint2", "dataint3", "dataint4",
    "datafloat", "x", "y", "z", "o", "speed", "condition_id", "comments",
)


def build_dbscript_rows(text: str) -> tuple[list[tuple], dict[str, int]]:
    """Flatten every ``dbscripts_on_*`` table into ``dbscripts`` rows.

    CMaNGOS orders a script's rows by ``(delay, priority)``; the step column
    preserves that order so the interpreter can replay absolute delays.
    """
    rows: list[tuple] = []
    counts: dict[str, int] = {}
    for table, script_type in SCRIPT_DB_TABLES.items():
        _, raw_rows = wotlk_dump.rows(text, table)
        grouped: dict[int, list[dict]] = {}
        for raw in raw_rows:
            script_id = _sqlite_int(raw.get("id"))
            if script_id:
                grouped.setdefault(script_id, []).append(raw)
        table_count = 0
        for script_id, items in grouped.items():
            items.sort(key=lambda raw: (
                _sqlite_int(raw.get("delay")),
                _sqlite_int(raw.get("priority")),
            ))
            for step, raw in enumerate(items):
                rows.append((
                    script_type, script_id, step,
                    _sqlite_int(raw.get("delay")),
                    _sqlite_int(raw.get("priority")),
                    _sqlite_int(raw.get("command")),
                    _sqlite_int(raw.get("datalong")),
                    _sqlite_int(raw.get("datalong2")),
                    _sqlite_int(raw.get("datalong3")),
                    _sqlite_int(raw.get("buddy_entry")),
                    _sqlite_int(raw.get("search_radius")),
                    _sqlite_int(raw.get("data_flags")),
                    _sqlite_int(raw.get("dataint")),
                    _sqlite_int(raw.get("dataint2")),
                    _sqlite_int(raw.get("dataint3")),
                    _sqlite_int(raw.get("dataint4")),
                    _sqlite_float(raw.get("datafloat")),
                    _sqlite_float(raw.get("x")),
                    _sqlite_float(raw.get("y")),
                    _sqlite_float(raw.get("z")),
                    _sqlite_float(raw.get("o")),
                    _sqlite_float(raw.get("speed")),
                    _sqlite_int(raw.get("condition_id")),
                    _text_or_empty(raw.get("comments")),
                ))
                table_count += 1
        counts[table] = table_count
    return rows, counts


def build_script_data(text: str) -> dict[str, list[tuple]]:
    """Read every script table into plain tuples (frees the dump text)."""
    script_rows, _counts = build_dbscript_rows(text)
    _, texts = wotlk_dump.rows(text, "script_texts")
    _, ai_rows = wotlk_dump.rows(text, "creature_ai_scripts")
    _, random_rows = wotlk_dump.rows(text, "dbscript_random_templates")
    _, spell_rows = wotlk_dump.rows(text, "spell_scripts")
    return {
        "dbscripts": script_rows,
        "script_texts": [
            (
                _sqlite_int(row.get("entry")),
                _text_or_empty(row.get("content_default")),
                _sqlite_int(row.get("sound")),
                _sqlite_int(row.get("type")),
                _sqlite_int(row.get("language")),
                _sqlite_int(row.get("emote")),
                _sqlite_int(row.get("broadcast_text_id")),
            )
            for row in texts
        ],
        "creature_ai_scripts": [
            (
                _sqlite_int(row.get("id")),
                _sqlite_int(row.get("creature_id")),
                _sqlite_int(row.get("event_type")),
                _sqlite_int(row.get("event_inverse_phase_mask")),
                _sqlite_int(row.get("event_chance")),
                _sqlite_int(row.get("event_flags")),
                _sqlite_int(row.get("event_param1")),
                _sqlite_int(row.get("event_param2")),
                _sqlite_int(row.get("event_param3")),
                _sqlite_int(row.get("event_param4")),
                _sqlite_int(row.get("event_param5")),
                _sqlite_int(row.get("event_param6")),
                _sqlite_int(row.get("action1_type")),
                _sqlite_int(row.get("action1_param1")),
                _sqlite_int(row.get("action1_param2")),
                _sqlite_int(row.get("action1_param3")),
                _sqlite_int(row.get("action2_type")),
                _sqlite_int(row.get("action2_param1")),
                _sqlite_int(row.get("action2_param2")),
                _sqlite_int(row.get("action2_param3")),
                _sqlite_int(row.get("action3_type")),
                _sqlite_int(row.get("action3_param1")),
                _sqlite_int(row.get("action3_param2")),
                _sqlite_int(row.get("action3_param3")),
                _text_or_empty(row.get("comment")),
            )
            for row in ai_rows
        ],
        "dbscript_random_templates": [
            (
                _sqlite_int(row.get("id")),
                _sqlite_int(row.get("type")),
                _sqlite_int(row.get("target_id")),
                _sqlite_int(row.get("chance")),
            )
            for row in random_rows
        ],
        "spell_scripts": [
            (_sqlite_int(row.get("Id")), _text_or_empty(row.get("ScriptName")))
            for row in spell_rows
        ],
    }


def insert_script_data(con, data: dict[str, list[tuple]]) -> dict[str, int]:
    """Load the pre-built script data into the world database."""
    con.execute("DELETE FROM dbscripts")
    con.execute("DELETE FROM script_texts")
    con.execute("DELETE FROM creature_ai_scripts")
    con.execute("DELETE FROM dbscript_random_templates")
    con.execute("DELETE FROM spell_scripts")

    counts: dict[str, int] = {}
    con.executemany(
        f"INSERT OR REPLACE INTO dbscripts({', '.join(_DBSCRIPT_COLUMNS)}) "
        f"VALUES({', '.join('?' for _ in _DBSCRIPT_COLUMNS)})",
        data["dbscripts"],
    )
    counts["dbscripts"] = len(data["dbscripts"])
    con.executemany(
        "INSERT OR REPLACE INTO script_texts(entry, content, sound, type,"
        " language, emote, broadcast_text_id) VALUES(?,?,?,?,?,?,?)",
        data["script_texts"],
    )
    counts["script_texts"] = len(data["script_texts"])
    con.executemany(
        "INSERT OR REPLACE INTO creature_ai_scripts("
        "id, creature_id, event_type, event_inverse_phase_mask, event_chance,"
        " event_flags, event_param1, event_param2, event_param3,"
        " event_param4, event_param5, event_param6, action1_type,"
        " action1_param1, action1_param2, action1_param3, action2_type,"
        " action2_param1, action2_param2, action2_param3, action3_type,"
        " action3_param1, action3_param2, action3_param3, comment)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        data["creature_ai_scripts"],
    )
    counts["creature_ai_scripts"] = len(data["creature_ai_scripts"])
    con.executemany(
        "INSERT OR REPLACE INTO dbscript_random_templates("
        "id, type, target_id, chance) VALUES(?,?,?,?)",
        data["dbscript_random_templates"],
    )
    counts["dbscript_random_templates"] = len(data["dbscript_random_templates"])
    con.executemany(
        "INSERT OR REPLACE INTO spell_scripts(spell_id, script_name)"
        " VALUES(?,?)",
        data["spell_scripts"],
    )
    counts["spell_scripts"] = len(data["spell_scripts"])
    return counts


def import_scripts(dump_path: str, db_path: str) -> dict[str, int]:
    """Refresh only the script tables of an existing world database."""
    import sqlite3

    from src.world.creature import init_creature_db

    init_creature_db(db_path)
    text = wotlk_dump.read_dump(dump_path)
    data = build_script_data(text)
    _, menus = wotlk_dump.rows(text, "gossip_menu")
    _, options = wotlk_dump.rows(text, "gossip_menu_option")
    del text
    con = sqlite3.connect(db_path)
    try:
        counts = insert_script_data(con, data)
        # ``gossip_menu.script_id`` / ``gossip_menu_option.action_script_id``
        # are loaded by the full import; keep them fresh here as well so the
        # focused script refresh also enables the gossip hooks.
        menu_scripts = [
            (int(row.get("script_id") or 0), menu_id)
            for menu_id, row in _choose_menu_rows(menus).items()
        ]
        con.executemany(
            "UPDATE gossip_menus SET script_id = ? WHERE menu_id = ?",
            menu_scripts)
        option_scripts = [
            (int(row.get("action_script_id") or 0), menu_id, option_index)
            for (menu_id, option_index), row
            in _choose_options(options).items()
        ]
        con.executemany(
            "UPDATE gossip_options SET script_id = ?"
            " WHERE menu_id = ? AND option_index = ?",
            option_scripts)
        counts["gossip_menu_scripts"] = sum(
            1 for script_id, _menu in menu_scripts if script_id)
        counts["gossip_option_scripts"] = sum(
            1 for script_id, _menu, _index in option_scripts if script_id)
        con.commit()
        con.execute("PRAGMA optimize")
    finally:
        con.close()
    print(f"imported {counts['dbscripts']:,} DB script rows, "
          f"{counts['script_texts']:,} script texts, "
          f"{counts['creature_ai_scripts']:,} AI scripts, "
          f"{counts['gossip_menu_scripts']:,} gossip menu scripts")
    return counts



def import_vendors(dump_path: str, db_path: str) -> dict[str, int]:
    """Refresh only the vendor data of an existing world database.

    Fills ``npc_vendor`` and ``item_templates.buy_count`` without touching the
    creature, spell or character tables, so a database that was imported
    before vendors existed can be upgraded in one step.
    """
    import sqlite3

    from src.world.character_db import init_world_db
    from src.world.creature import init_creature_db

    started = time.time()
    text = wotlk_dump.read_dump(dump_path)
    _, raw_templates = wotlk_dump.rows(text, "creature_template")
    item_columns, raw_items = wotlk_dump.rows(text, "item_template")
    _, raw_vendor = wotlk_dump.rows(text, "npc_vendor")
    _, raw_vendor_template = wotlk_dump.rows(text, "npc_vendor_template")
    del text

    init_creature_db(db_path)
    init_world_db(db_path)
    rows = build_vendor_rows(raw_vendor, raw_vendor_template, raw_templates)
    con = sqlite3.connect(db_path)
    try:
        vendor_items = insert_vendor_rows(con, rows)
        # Older world databases were built from dumps that lack many 3.x items
        # (inscription parchments, northrend goods...).  Add only the missing
        # templates so existing, hand-seeded rows stay untouched.
        known = {row[0] for row in con.execute("SELECT entry FROM item_templates")}
        missing = [row for row in raw_items if _sqlite_int(row.get("entry")) not in known]
        added_items = _insert_mapped(
            con, "item_templates", _item_template_map(item_columns), missing,
            float_columns=ITEM_TEMPLATE_FLOATS, text_columns=ITEM_TEMPLATE_TEXTS,
        )
        con.executemany(
            "UPDATE item_templates SET buy_count = ? WHERE entry = ?",
            [(max(1, _sqlite_int(row.get("BuyCount"))), _sqlite_int(row.get("entry")))
             for row in raw_items],
        )
        con.commit()
    finally:
        con.close()
    vendors = len({row[0] for row in rows})
    print(f"imported {vendor_items:,} vendor items for {vendors:,} vendors "
          f"and {added_items:,} missing item templates "
          f"in {time.time() - started:.1f}s")
    return {"vendor_items": vendor_items, "vendors": vendors, "items_added": added_items}


def import_trainers(dump_path: str, db_path: str) -> dict[str, int]:
    """Refresh the three CMaNGOS trainer tables and template trainer columns.

    This is the focused variant for an already imported world database; the
    full :func:`import_world` does the same work from data it has already read.
    """
    text = wotlk_dump.read_dump(dump_path)
    _, raw_trainers = wotlk_dump.rows(text, "npc_trainer")
    _, raw_templates = wotlk_dump.rows(text, "npc_trainer_template")
    _, raw_greetings = wotlk_dump.rows(text, "trainer_greeting")
    _, raw_creatures = wotlk_dump.rows(text, "creature_template")

    from src.world.creature import init_creature_db

    init_creature_db(db_path)
    import sqlite3

    con = sqlite3.connect(db_path)
    try:
        con.execute("PRAGMA synchronous=OFF")
        con.execute("DELETE FROM npc_trainer")
        con.execute("DELETE FROM npc_trainer_template")
        con.execute("DELETE FROM trainer_greeting")
        counts = {
            "npc_trainer": _insert_mapped(
                con, "npc_trainer", TRAINER_MAP, raw_trainers),
            "npc_trainer_template": _insert_mapped(
                con, "npc_trainer_template", TRAINER_TEMPLATE_MAP,
                raw_templates),
            "trainer_greeting": _insert_mapped(
                con, "trainer_greeting", TRAINER_GREETING_MAP, raw_greetings,
                text_columns=frozenset(("text",))),
        }
        updates = [
            (
                int(row.get("TrainerType") or 0),
                int(row.get("TrainerSpell") or 0),
                int(row.get("TrainerClass") or 0),
                int(row.get("TrainerRace") or 0),
                int(row.get("TrainerTemplateId") or 0),
                int(row.get("Entry") or 0),
            )
            for row in raw_creatures
            if int(row.get("Entry") or 0)
        ]
        con.executemany(
            "UPDATE creature_templates SET trainer_type = ?,"
            " trainer_spell = ?, trainer_class = ?, trainer_race = ?,"
            " trainer_template_id = ? WHERE entry = ?",
            updates,
        )
        counts["creature_trainers"] = len(updates)
        con.commit()
        con.execute("PRAGMA optimize")
    finally:
        con.close()
    return counts


def import_world(dump_path: str, db_path: str, clear: bool = True,
                 include_instances: bool = True,
                 rune_cost_dbc: str | None = None,
                 spell_duration_dbc: str | None = None) -> dict[str, int]:
    started = time.time()
    text = wotlk_dump.read_dump(dump_path)
    print(f"loaded {len(text):,} bytes from {dump_path}")

    _, raw_templates = wotlk_dump.rows(text, "creature_template")
    _, raw_spawns = wotlk_dump.rows(text, "creature")
    _, raw_menus = wotlk_dump.rows(text, "gossip_menu")
    _, raw_options = wotlk_dump.rows(text, "gossip_menu_option")
    _, raw_npc_text = wotlk_dump.rows(text, "npc_text")
    _, raw_npc_text_broadcast = wotlk_dump.rows(text, "npc_text_broadcast_text")
    _, raw_broadcast_text = wotlk_dump.rows(text, "broadcast_text")
    _, raw_spell_template = wotlk_dump.rows(text, "spell_template")
    _, raw_creature_template_spells = wotlk_dump.rows(text, "creature_template_spells")
    _, raw_creature_spell_list = wotlk_dump.rows(text, "creature_spell_list")
    _, raw_creature_spell_list_entry = wotlk_dump.rows(
        text, "creature_spell_list_entry")
    _, raw_creature_spell_targeting = wotlk_dump.rows(
        text, "creature_spell_targeting")
    _, raw_creature_model_info = wotlk_dump.rows(text, "creature_model_info")
    _, raw_creature_template_classlevelstats = wotlk_dump.rows(text, "creature_template_classlevelstats")
    _, raw_player_classlevelstats = wotlk_dump.rows(text, "player_classlevelstats")
    _, raw_player_levelstats = wotlk_dump.rows(text, "player_levelstats")
    _, raw_creature_loot_template = wotlk_dump.rows(text, "creature_loot_template")
    _, raw_reference_loot_template = wotlk_dump.rows(text, "reference_loot_template")
    _, raw_creature_equip_template = wotlk_dump.rows(text, "creature_equip_template")
    _, raw_creature_immunities = wotlk_dump.rows(text, "creature_immunities")
    _, raw_creature_cooldowns = wotlk_dump.rows(text, "creature_cooldowns")
    _, raw_spell_cone = wotlk_dump.rows(text, "spell_cone")
    _, raw_spell_target_position = wotlk_dump.rows(text, "spell_target_position")
    _, raw_playercreateinfo_spell = wotlk_dump.rows(
        text, "playercreateinfo_spell")
    _, raw_playercreateinfo_action = wotlk_dump.rows(
        text, "playercreateinfo_action")
    _, raw_creature_movement = wotlk_dump.rows(text, "creature_movement")
    _, raw_creature_movement_template = wotlk_dump.rows(
        text, "creature_movement_template")
    item_columns, raw_item_template = wotlk_dump.rows(text, "item_template")
    item_map = _item_template_map(item_columns)
    quest_tables = read_quest_tables(text)
    _, raw_npc_vendor = wotlk_dump.rows(text, "npc_vendor")
    _, raw_npc_vendor_template = wotlk_dump.rows(text, "npc_vendor_template")
    _, raw_npc_trainer = wotlk_dump.rows(text, "npc_trainer")
    _, raw_npc_trainer_template = wotlk_dump.rows(text, "npc_trainer_template")
    _, raw_trainer_greeting = wotlk_dump.rows(text, "trainer_greeting")
    _, raw_safe_locs = wotlk_dump.rows(text, "world_safe_locs")
    _, raw_graveyard_zones = wotlk_dump.rows(text, "game_graveyard_zone")
    gameobject_tables = read_gameobject_tables(text)
    _, raw_game_event_creature = wotlk_dump.rows(text, "game_event_creature")
    creature_pool_tables = {t: wotlk_dump.rows(text, t)[1] for t in (
        "pool_creature", "pool_creature_template", "creature_spawn_entry",
        *SPAWN_GROUP_TABLES)}
    script_data_rows = build_script_data(text)
    del text

    rune_cost_rows = read_rune_cost_dbc(rune_cost_dbc) if rune_cost_dbc else []
    duration_rows = (read_spell_duration_dbc(spell_duration_dbc)
                     if spell_duration_dbc else [])

    template_rows = [_template_row(row) for row in raw_templates]
    known_entries = {row[0] for row in template_rows}

    entry_for = resolve_spawn_entries(
        creature_pool_tables.get("creature_spawn_entry"), creature_pool_tables,
        SPAWN_GROUP_CREATURE, known_entries)
    spawn_rows, skipped = build_creature_spawn_rows(raw_spawns, known_entries, entry_for)
    skipped_missing = skipped["missing_template"]
    skipped_phase = skipped["phase"]
    skipped_mask = skipped["spawn_mask"]

    # Waypoint paths.  ``creature_movement.Id`` is the spawn GUID, so rows for
    # spawns that were filtered out (other phases, missing templates) are
    # dropped as well.  ``creature_movement_template`` is keyed by entry and
    # optional path id.
    movement_rows = build_creature_movement_rows(
        raw_creature_movement, {row[0] for row in spawn_rows})

    movement_template_rows = []
    for row in raw_creature_movement_template:
        entry = int(row.get("Entry") or 0)
        if entry not in known_entries:
            continue
        movement_template_rows.append((
            entry,
            int(row.get("PathId") or 0),
            int(row.get("Point") or 0),
            float(row.get("PositionX") or 0.0),
            float(row.get("PositionY") or 0.0),
            float(row.get("PositionZ") or 0.0),
            float(row.get("Orientation") or 0.0),
            int(row.get("WaitTime") or 0),
            int(row.get("ScriptId") or 0),
            _text_or_empty(row.get("Comment")),
        ))

    menu_rows = []
    for menu_id, row in sorted(_choose_menu_rows(raw_menus).items()):
        menu_rows.append((
            menu_id, int(row.get("text_id") or 0),
            int(row.get("script_id") or 0),
        ))
    option_rows = []
    for (menu_id, option_index), row in sorted(_choose_options(raw_options).items()):
        action_menu = int(row.get("action_menu_id") or 0)
        if action_menu < 0:
            action_menu = 0
        option_rows.append((
            menu_id,
            option_index,
            int(row.get("option_id") or 0),
            int(row.get("option_icon") or 0),
            int(row.get("box_coded") or 0),
            int(row.get("box_money") or 0),
            _normalise_option_text(row),
            _text_or_empty(row.get("box_text")),
            action_menu,
            0,
            int(row.get("action_script_id") or 0),
        ))

    npc_text_rows = build_npc_text_rows(
        raw_npc_text, raw_npc_text_broadcast, raw_broadcast_text)

    # The worldserver's schema lives in src/world/creature.py.  Drop the spell
    # tables first so a changed spell_tables.sql is applied to existing data
    # instead of silently keeping the old columns.
    import sqlite3

    pre = sqlite3.connect(db_path)
    try:
        for table in SPELL_TABLES:
            pre.execute(f"DROP TABLE IF EXISTS {table}")
        pre.commit()
    finally:
        pre.close()

    # Import lazily so this tool also works from a source checkout without
    # starting the server.
    from src.world.creature import init_creature_db

    init_creature_db(db_path)
    # ``item_templates`` lives in the world bank; loot rows and equipped gear
    # are useless without it, so make sure it exists before filling it.
    from src.world.character_db import init_world_db

    init_world_db(db_path)

    con = sqlite3.connect(db_path)
    try:
        con.execute("PRAGMA synchronous=OFF")
        if clear:
            con.execute("DELETE FROM creature_spawns")
            con.execute("DELETE FROM creature_movement")
            con.execute("DELETE FROM creature_movement_template")
            con.execute("DELETE FROM gossip_options")
            con.execute("DELETE FROM gossip_menus")
            con.execute("DELETE FROM npc_text")
            con.execute("DELETE FROM npc_trainer")
            con.execute("DELETE FROM npc_trainer_template")
            con.execute("DELETE FROM trainer_greeting")
            con.execute("DELETE FROM creature_templates")

        template_sql = (
            f"INSERT OR REPLACE INTO creature_templates({', '.join(TEMPLATE_COLUMNS)}) "
            f"VALUES({', '.join('?' for _ in TEMPLATE_COLUMNS)})"
        )
        spawn_sql = (
            f"INSERT OR REPLACE INTO creature_spawns({', '.join(SPAWN_COLUMNS)}) "
            f"VALUES({', '.join('?' for _ in SPAWN_COLUMNS)})"
        )
        con.executemany(template_sql, template_rows)
        con.executemany(
            "INSERT OR REPLACE INTO gossip_menus(menu_id, text_id, script_id)"
            " VALUES(?,?,?)",
            menu_rows,
        )
        con.executemany(
            "INSERT OR REPLACE INTO gossip_options("
            "menu_id, option_index, option_type, icon, coded, box_money, text, "
            "box_text, action_menu_id, action_text_id, script_id)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            option_rows,
        )
        con.executemany(NPC_TEXT_INSERT_SQL, npc_text_rows)
        con.executemany(spawn_sql, spawn_rows)
        con.executemany(
            "INSERT OR REPLACE INTO creature_movement("
            "id, point, position_x, position_y, position_z, orientation,"
            " wait_time, script_id, comment) VALUES(?,?,?,?,?,?,?,?,?)",
            movement_rows,
        )
        con.executemany(
            "INSERT OR REPLACE INTO creature_movement_template("
            "entry, path_id, point, position_x, position_y, position_z,"
            " orientation, wait_time, script_id, comment)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            movement_template_rows,
        )

        counts = {
            "spells": _insert_mapped(
                con, "spell_templates", SPELL_TEMPLATE_MAP, raw_spell_template,
                float_columns=SPELL_FLOAT_SQLITE_COLUMNS,
                text_columns=SPELL_TEXT_SQLITE_COLUMNS,
            ),
            "creature_template_spells": _insert_mapped(
                con, "creature_template_spells", CREATURE_TEMPLATE_SPELLS_MAP,
                raw_creature_template_spells,
            ),
            "creature_spell_list": _insert_mapped(
                con, "creature_spell_list", CREATURE_SPELL_LIST_MAP,
                raw_creature_spell_list, text_columns=frozenset(("comments",)),
            ),
            "creature_spell_list_entry": _insert_mapped(
                con, "creature_spell_list_entry",
                CREATURE_SPELL_LIST_ENTRY_MAP,
                raw_creature_spell_list_entry,
                text_columns=frozenset(("name",)),
            ),
            "creature_spell_targeting": _insert_mapped(
                con, "creature_spell_targeting",
                CREATURE_SPELL_TARGETING_MAP,
                raw_creature_spell_targeting,
                text_columns=frozenset(("comments",)),
            ),
            "creature_model_info": _insert_mapped(
                con, "creature_model_info", CREATURE_MODEL_INFO_MAP,
                raw_creature_model_info,
            ),
            "creature_template_classlevelstats": _insert_mapped(
                con, "creature_template_classlevelstats",
                CREATURE_CLASSLEVELSTATS_MAP,
                raw_creature_template_classlevelstats,
                float_columns=CREATURE_CLASSLEVELSTATS_FLOATS,
            ),
            "player_classlevelstats": _insert_mapped(
                con, "player_classlevelstats",
                PLAYER_CLASSLEVELSTATS_MAP,
                raw_player_classlevelstats,
            ),
            "player_levelstats": _insert_mapped(
                con, "player_levelstats",
                PLAYER_LEVELSTATS_MAP,
                raw_player_levelstats,
            ),
            "creature_loot_template": insert_loot_table(
                con, "creature_loot_template", raw_creature_loot_template),
            "reference_loot_template": insert_loot_table(
                con, "reference_loot_template", raw_reference_loot_template),
            "creature_equip_template": _insert_mapped(
                con, "creature_equip_template", CREATURE_EQUIP_TEMPLATE_MAP,
                raw_creature_equip_template,
            ),
            "creature_immunities": _insert_mapped(
                con, "creature_immunities", CREATURE_IMMUNITIES_MAP,
                raw_creature_immunities,
            ),
            "creature_cooldowns": _insert_mapped(
                con, "creature_cooldowns", CREATURE_COOLDOWNS_MAP,
                raw_creature_cooldowns,
            ),
            "spell_cone": _insert_mapped(
                con, "spell_cone", SPELL_CONE_MAP, raw_spell_cone,
                float_columns=frozenset(("cone_degrees",)),
            ),
            "spell_target_position": _insert_mapped(
                con, "spell_target_position", SPELL_TARGET_POSITION_MAP,
                raw_spell_target_position,
            ),
            "spell_rune_cost": _insert_rune_costs(con, rune_cost_rows),
            "spell_duration": _insert_spell_durations(con, duration_rows),
            "playercreateinfo_spell": _insert_mapped(
                con, "playercreateinfo_spell", PLAYERCREATEINFO_SPELL_MAP,
                raw_playercreateinfo_spell,
                text_columns=frozenset(("note",)),
            ),
            "playercreateinfo_action": _insert_mapped(
                con, "playercreateinfo_action", PLAYERCREATEINFO_ACTION_MAP,
                raw_playercreateinfo_action,
            ),
            "item_templates": _insert_mapped(
                con, "item_templates", item_map, raw_item_template,
                float_columns=ITEM_TEMPLATE_FLOATS,
                text_columns=ITEM_TEMPLATE_TEXTS,
            ),
            "npc_vendor": insert_vendor_rows(
                con,
                build_vendor_rows(raw_npc_vendor, raw_npc_vendor_template,
                                  raw_templates),
            ),
            "npc_trainer": _insert_mapped(
                con, "npc_trainer", TRAINER_MAP, raw_npc_trainer),
            "npc_trainer_template": _insert_mapped(
                con, "npc_trainer_template", TRAINER_TEMPLATE_MAP,
                raw_npc_trainer_template),
            "trainer_greeting": _insert_mapped(
                con, "trainer_greeting", TRAINER_GREETING_MAP,
                raw_trainer_greeting, text_columns=frozenset(("text",))),
        }
        counts.update(insert_graveyard_rows(
            con, raw_safe_locs, raw_graveyard_zones))

        # CMaNGOS spell_template only ships SchoolMask, while the server stores
        # the single school index used by the client packets.  Derive it from
        # the lowest set bit of the mask (bit 0 = physical, 1 = holy, 2 = fire,
        # 3 = nature, 4 = frost, 5 = shadow, 6 = arcane).
        school_updates = [
            ((mask & -mask).bit_length() - 1, spell_id)
            for spell_id, mask in con.execute(
                "SELECT id, school_mask FROM spell_templates WHERE school_mask <> 0"
            )
        ]
        con.executemany(
            "UPDATE spell_templates SET school = ? WHERE id = ?", school_updates
        )

        # The import replaced the hand-written starter rows, and the dump has no
        # usable sound column, so restore the sheath/sound overrides the client
        # needs to attach an equipped weapon.
        from src.world.character_db import _seed_starter_items

        _seed_starter_items(con)

        counts.update(insert_quest_tables(con, quest_tables))
        counts["creature_events"] = insert_creature_event_rows(
            con, build_event_rows(raw_game_event_creature,
                                  (row[0] for row in spawn_rows)))
        go_templates, go_spawns, _go_skipped = build_gameobject_rows(gameobject_tables)
        counts.update(insert_gameobject_rows(
            con, go_templates, go_spawns,
            build_gameobject_event_rows(gameobject_tables, go_spawns),
            gameobject_tables.get("gameobject_loot_template") or ()))
        counts["gameobject_pool_members"] = insert_gameobject_pool_rows(
            con, build_gameobject_pool_rows(gameobject_tables, go_spawns))
        counts["page_text"] = insert_page_text_rows(
            con, gameobject_tables.get("page_text"))
        counts.update(insert_script_data(con, script_data_rows))
        # After the game object pools, which rewrite pool_templates.
        counts["creature_pool_members"] = insert_creature_pool_rows(
            con, *build_creature_pool_rows(creature_pool_tables, spawn_rows))

        con.commit()
        con.execute("PRAGMA optimize")
    finally:
        con.close()

    stats = {
        "templates": len(template_rows),
        "spawns": len(spawn_rows),
        "movement_rows": len(movement_rows),
        "movement_template_rows": len(movement_template_rows),
        "menus": len(menu_rows),
        "options": len(option_rows),
        "npc_text": len(npc_text_rows),
        "skipped_missing_template": skipped_missing,
        "skipped_phase": skipped_phase,
        "skipped_spawn_mask": skipped_mask,
        "spells": counts["spells"],
        "rune_costs": counts["spell_rune_cost"],
        "spell_durations": counts["spell_duration"],
        "starter_spells": counts["playercreateinfo_spell"],
        "starter_actions": counts["playercreateinfo_action"],
        "loot_rows": counts["creature_loot_template"],
        "reference_loot_rows": counts["reference_loot_template"],
        "items": counts["item_templates"],
        "quests": counts["quest_templates"],
        "quest_starters": counts["creature_quest_starters"],
        "quest_enders": counts["creature_quest_enders"],
        "vendor_items": counts["npc_vendor"],
        "gameobject_templates": counts["gameobject_templates"],
        "gameobject_spawns": counts["gameobject_spawns"],
        "creature_events": counts["creature_events"],
        "dbscripts": counts.get("dbscripts", 0),
        "script_texts": counts.get("script_texts", 0),
        "creature_ai_scripts": counts.get("creature_ai_scripts", 0),
        "graveyard_locations": counts["graveyard_locations"],
        "graveyard_zones": counts["graveyard_zones"],
    }
    print(
        f"imported {stats['templates']:,} templates, {stats['spawns']:,} spawns, "
        f"{stats['movement_rows']:,} waypoint rows, "
        f"{stats['movement_template_rows']:,} waypoint template rows, "
        f"{stats['menus']:,} gossip menus, {stats['options']:,} options, "
        f"{stats['npc_text']:,} NPC texts, {stats['spells']:,} spells, "
        f"{stats['rune_costs']:,} rune costs, "
        f"{stats['spell_durations']:,} spell durations, "
        f"{stats['starter_spells']:,} starter spells, "
        f"{stats['starter_actions']:,} starter actions, "
        f"{stats['loot_rows']:,} loot rows, {stats['items']:,} item templates, "
        f"{stats['quests']:,} quests, {stats['vendor_items']:,} vendor items, "
        f"{stats['gameobject_templates']:,} game object templates, "
        f"{stats['gameobject_spawns']:,} game object spawns, "
        f"{stats['graveyard_locations']:,} graveyard locations, "
        f"{stats['creature_events']:,} world-event creatures, "
        f"{stats['dbscripts']:,} DB script rows "
        f"in {time.time() - started:.1f}s"
    )
    print(
        f"skipped {skipped_missing:,} spawns with a missing template, "
        f"{skipped_phase:,} non-default phase and {skipped_mask:,} non-normal "
        "spawn-mask rows"
    )
    return stats


SPAWN_GROUP_TABLES = ("spawn_group", "spawn_group_spawn", "spawn_group_entry")
GAMEOBJECT_DUMP_TABLES = ("gameobject_template", "gameobject", "gameobject_addon",
                          "gameobject_spawn_entry", "game_event_gameobject",
                          "gameobject_loot_template", "pool_gameobject",
                          "pool_gameobject_template", "pool_template", "pool_pool",
                          "page_text", *SPAWN_GROUP_TABLES)

# CMaNGOS gameobject_template column -> server column.
_GO_TEMPLATE_DUMP = {
    "entry": "entry", "type": "type", "display_id": "displayId", "name": "name",
    "icon_name": "IconName", "cast_bar_caption": "castBarCaption", "unk1": "unk1",
    "faction": "faction", "flags": "flags", "extra_flags": "ExtraFlags",
    "size": "size", "min_gold": "mingold", "max_gold": "maxgold",
    "script_name": "ScriptName",
    **{f"quest_item{i}": f"questItem{i}" for i in range(1, 7)},
    **{f"data{i}": f"data{i}" for i in range(24)},
}
_GO_TEXT_COLUMNS = {"name", "icon_name", "cast_bar_caption", "unk1", "script_name"}


def read_gameobject_tables(text: str) -> dict:
    return {table: wotlk_dump.rows(text, table)[1] for table in GAMEOBJECT_DUMP_TABLES}


def build_event_rows(raw_rows, kept_guids) -> list[tuple]:
    """``(guid, event)`` pairs from a ``game_event_*`` table for kept spawns."""
    kept = set(kept_guids)
    pairs = {
        (_sqlite_int(r.get("guid")), _sqlite_int(r.get("event")))
        for r in raw_rows or []
    }
    return sorted((guid, event) for guid, event in pairs if guid in kept and event)


def build_gameobject_event_rows(tables: dict, spawn_rows) -> list[tuple]:
    """``(guid, event)`` pairs from ``game_event_gameobject`` for kept spawns."""
    return build_event_rows(tables.get("game_event_gameobject"),
                            (row[0] for row in spawn_rows))


def insert_creature_event_rows(con, rows) -> int:
    """Replace ``creature_events`` with ``rows``."""
    from src.world import creature

    con.executescript(creature.CREATE_CREATURE_EVENTS_SQL)
    con.execute("DELETE FROM creature_events")
    con.executemany("INSERT INTO creature_events(guid, event) VALUES(?, ?)", list(rows))
    return len(rows)


def import_events(dump_path: str, db_path: str) -> dict[str, int]:
    """``--events-only``: refresh which creature/object spawns belong to events."""
    import sqlite3

    started = time.time()
    text = wotlk_dump.read_dump(dump_path)
    _, raw_creature = wotlk_dump.rows(text, "game_event_creature")
    _, raw_gameobject = wotlk_dump.rows(text, "game_event_gameobject")
    del text
    from src.world import gameobject

    con = sqlite3.connect(db_path)
    try:
        con.executescript(gameobject.CREATE_GAMEOBJECT_SQL)
        creature_rows = build_event_rows(
            raw_creature, (g for (g,) in con.execute("SELECT guid FROM creature_spawns")))
        gameobject_rows = build_event_rows(
            raw_gameobject, (g for (g,) in con.execute("SELECT guid FROM gameobject_spawns")))
        counts = {"creature_events": insert_creature_event_rows(con, creature_rows)}
        con.execute("DELETE FROM gameobject_events")
        con.executemany("INSERT INTO gameobject_events(guid, event) VALUES(?, ?)",
                        gameobject_rows)
        counts["gameobject_events"] = len(gameobject_rows)
        con.commit()
    finally:
        con.close()
    print(f"imported {counts['creature_events']:,} creature and "
          f"{counts['gameobject_events']:,} game object world-event links "
          f"in {time.time() - started:.1f}s")
    return counts


# CMaNGOS ``spawn_group`` (the newer grouping): ``MaxCount`` spawns of a group
# exist at a time, like a pool.  They become pools with ids above this base so
# they never collide with ``pool_template`` entries.
SPAWN_GROUP_POOL_BASE = 10_000_000
SPAWN_GROUP_CREATURE = 0
SPAWN_GROUP_GAMEOBJECT = 1


def build_spawn_group_pools(tables: dict, kind: int, spawn_rows) -> tuple[list, list]:
    """``(members, pool_templates)`` for the ``spawn_group`` rows of one kind.

    Only groups with a ``MaxCount`` limit and no ``WorldState`` condition are
    converted: groups gated by a world state (day/night RP, battleground
    holidays) need a world-state system and keep spawning as before.
    """
    kept = {row[0] for row in spawn_rows}
    groups = {}
    for r in tables.get("spawn_group") or []:
        if (_sqlite_int(r.get("Type")) == kind and _sqlite_int(r.get("MaxCount")) > 0
                and not _sqlite_int(r.get("WorldState"))):
            groups[_sqlite_int(r.get("Id"))] = r
    members = []
    used = set()
    for r in tables.get("spawn_group_spawn") or []:
        group, guid = _sqlite_int(r.get("Id")), _sqlite_int(r.get("Guid"))
        if group in groups and guid in kept:
            members.append((guid, SPAWN_GROUP_POOL_BASE + group, _sqlite_float(r.get("Chance"))))
            used.add(group)
    templates = [(SPAWN_GROUP_POOL_BASE + g, _sqlite_int(groups[g].get("MaxCount")),
                  _text_or_empty(groups[g].get("Name"))) for g in sorted(used)]
    return sorted(members), templates


def merge_pool_members(primary, extra) -> list[tuple]:
    """``pool_*`` membership wins over a ``spawn_group`` for the same guid."""
    taken = {row[0] for row in primary}
    return sorted(list(primary) + [row for row in extra if row[0] not in taken])


def _pick_entry(guid: int, options: list[tuple[int, int]]) -> int:
    """One entry for a spawn, reproducible per guid.

    ``options`` is ``[(entry, chance)]``; a chance of 0 shares what the
    explicit chances leave (CMaNGOS ``SpawnGroup`` entry roll).
    """
    import random

    rng = random.Random(int(guid))
    explicit = [(e, c) for e, c in options if c > 0]
    equal = [e for e, c in options if c <= 0]
    roll = rng.random() * 100.0
    for entry, chance in explicit:
        roll -= chance
        if roll < 0:
            return entry
    pool = equal or [e for e, _ in options]
    return rng.choice(pool)


def resolve_spawn_entries(spawn_entry_rows, group_tables: dict, kind: int,
                          known_entries) -> dict[int, int]:
    """Entry for spawns stored with ``id = 0``.

    CMaNGOS picks it at spawn time from ``creature_spawn_entry`` /
    ``gameobject_spawn_entry`` (one of the listed entries) or, for spawns in
    a ``spawn_group``, from ``spawn_group_entry``.  The import makes the
    choice once, seeded by the guid, so it is reproducible.
    """
    by_guid: dict[int, list[tuple[int, int]]] = {}
    for r in spawn_entry_rows or []:
        entry = _sqlite_int(r.get("entry"))
        if entry in known_entries:
            by_guid.setdefault(_sqlite_int(r.get("guid")), []).append((entry, 0))
    group_kind = {_sqlite_int(r.get("Id")): _sqlite_int(r.get("Type"))
                  for r in group_tables.get("spawn_group") or []}
    group_entries: dict[int, list[tuple[int, int]]] = {}
    for r in group_tables.get("spawn_group_entry") or []:
        entry = _sqlite_int(r.get("Entry"))
        if entry in known_entries:
            group_entries.setdefault(_sqlite_int(r.get("Id")), []).append(
                (entry, _sqlite_int(r.get("Chance"))))
    for r in group_tables.get("spawn_group_spawn") or []:
        group, guid = _sqlite_int(r.get("Id")), _sqlite_int(r.get("Guid"))
        if group_kind.get(group) == kind and group in group_entries and guid not in by_guid:
            by_guid[guid] = group_entries[group]
    return {guid: _pick_entry(guid, sorted(options)) for guid, options in by_guid.items()}


def build_creature_spawn_rows(raw_spawns, known_entries,
                              entry_for: dict[int, int] | None = None,
                              only_zero_id: bool = False) -> tuple[list[tuple], dict]:
    """``creature_spawns`` rows (see ``SPAWN_COLUMNS``) and the skip counts.

    ``entry_for`` resolves spawns stored with ``id = 0``; ``only_zero_id``
    keeps just those (the ``--spawn-entries-only`` upgrade).
    """
    entry_for = entry_for or {}
    rows = []
    skipped = {"missing_template": 0, "phase": 0, "spawn_mask": 0}
    for row in raw_spawns:
        stored = int(row.get("id") or 0)
        if only_zero_id and stored:
            continue
        if int(row.get("spawnMask") or 0) & 1 == 0:
            skipped["spawn_mask"] += 1
            continue
        if int(row.get("phaseMask") or 0) != 1:
            skipped["phase"] += 1
            continue
        guid = int(row["guid"])
        entry = stored or entry_for.get(guid, 0)
        if entry not in known_entries:
            skipped["missing_template"] += 1
            continue
        rows.append((
            guid,
            entry,
            int(row.get("map") or 0),
            0,
            float(row.get("position_x") or 0.0),
            float(row.get("position_y") or 0.0),
            float(row.get("position_z") or 0.0),
            float(row.get("orientation") or 0.0),
            0,
            int(row.get("spawntimesecsmin") or 0),
            # ``MovementType`` and ``spawndist`` are per-spawn overrides.  A
            # missing value stays -1/0.0 so the runtime can fall back to the
            # template or a heuristic instead of forcing every creature idle.
            int(row.get("MovementType") if row.get("MovementType") is not None else -1),
            float(row.get("spawndist") or 0.0),
        ))
    return rows, skipped


def build_creature_movement_rows(raw_movement, spawn_guids) -> list[tuple]:
    rows = []
    for row in raw_movement or []:
        guid = int(row.get("Id") or 0)
        if guid not in spawn_guids:
            continue
        rows.append((
            guid,
            int(row.get("Point") or 0),
            float(row.get("PositionX") or 0.0),
            float(row.get("PositionY") or 0.0),
            float(row.get("PositionZ") or 0.0),
            float(row.get("Orientation") or 0.0),
            int(row.get("WaitTime") or 0),
            int(row.get("ScriptId") or 0),
            _text_or_empty(row.get("Comment")),
        ))
    return rows


def import_spawn_entries(dump_path: str, db_path: str) -> dict[str, int]:
    """``--spawn-entries-only``: add the creatures stored with ``id = 0``.

    Existing spawns (and their runtime state) are left alone; the new ones
    get their waypoints, and the world-event links and pools are refreshed
    so they cover them too.
    """
    import sqlite3

    started = time.time()
    text = wotlk_dump.read_dump(dump_path)
    _, raw_spawns = wotlk_dump.rows(text, "creature")
    _, raw_movement = wotlk_dump.rows(text, "creature_movement")
    _, raw_events = wotlk_dump.rows(text, "game_event_creature")
    tables = {t: wotlk_dump.rows(text, t)[1] for t in (
        "creature_spawn_entry", "pool_creature", "pool_creature_template",
        *SPAWN_GROUP_TABLES)}
    del text
    con = sqlite3.connect(db_path)
    try:
        known = {e for (e,) in con.execute("SELECT entry FROM creature_templates")}
        entry_for = resolve_spawn_entries(tables["creature_spawn_entry"], tables,
                                          SPAWN_GROUP_CREATURE, known)
        rows, skipped = build_creature_spawn_rows(raw_spawns, known, entry_for,
                                                  only_zero_id=True)
        existing = {g for (g,) in con.execute("SELECT guid FROM creature_spawns")}
        rows = [row for row in rows if row[0] not in existing]
        con.executemany(
            f"INSERT INTO creature_spawns({', '.join(SPAWN_COLUMNS)}) "
            f"VALUES({', '.join('?' for _ in SPAWN_COLUMNS)})", rows)
        con.executemany(
            "INSERT OR REPLACE INTO creature_movement("
            "id, point, position_x, position_y, position_z, orientation,"
            " wait_time, script_id, comment) VALUES(?,?,?,?,?,?,?,?,?)",
            build_creature_movement_rows(raw_movement, {row[0] for row in rows}))
        all_spawns = con.execute("SELECT guid, entry FROM creature_spawns").fetchall()
        events = insert_creature_event_rows(
            con, build_event_rows(raw_events, (g for g, _e in all_spawns)))
        pooled = insert_creature_pool_rows(con, *build_creature_pool_rows(tables, all_spawns))
        con.commit()
    finally:
        con.close()
    print(f"added {len(rows):,} creature spawns stored with id 0 "
          f"({skipped['missing_template']:,} without a known entry); "
          f"{events:,} world-event links, {pooled:,} pooled creatures "
          f"in {time.time() - started:.1f}s")
    return {"added": len(rows), "events": events, "pooled": pooled, **skipped}


def build_pool_members(direct_rows, template_rows, spawn_rows) -> list[tuple]:
    """``(guid, pool, chance)`` for the kept spawns.

    ``pool_<kind>`` names spawns directly; ``pool_<kind>_template`` puts every
    spawn of a template into a pool (a direct row wins).
    """
    entry_of = {row[0]: row[1] for row in spawn_rows}
    members: dict[int, tuple] = {}
    by_template: dict[int, tuple[int, float]] = {}
    for r in template_rows or []:
        by_template[_sqlite_int(r.get("id"))] = (
            _sqlite_int(r.get("pool_entry")), _sqlite_float(r.get("chance")))
    for guid, entry in entry_of.items():
        if entry in by_template:
            pool, chance = by_template[entry]
            members[guid] = (guid, pool, chance)
    for r in direct_rows or []:
        guid = _sqlite_int(r.get("guid"))
        if guid in entry_of:
            members[guid] = (guid, _sqlite_int(r.get("pool_entry")),
                             _sqlite_float(r.get("chance")))
    return sorted(members.values())


def build_gameobject_pool_rows(tables: dict, spawn_rows) -> dict[str, list[tuple]]:
    """Game object pool membership for the kept spawns, plus the pool tree."""
    members = build_pool_members(tables.get("pool_gameobject"),
                                 tables.get("pool_gameobject_template"), spawn_rows)
    group_members, group_templates = build_spawn_group_pools(
        tables, SPAWN_GROUP_GAMEOBJECT, spawn_rows)
    members = merge_pool_members(members, group_members)
    templates = sorted({
        (_sqlite_int(r.get("entry")), _sqlite_int(r.get("max_limit")),
         _text_or_empty(r.get("description")))
        for r in tables.get("pool_template") or []} | set(group_templates))
    pools = sorted({
        (_sqlite_int(r.get("pool_id")), _sqlite_int(r.get("mother_pool")),
         _sqlite_float(r.get("chance")))
        for r in tables.get("pool_pool") or []})
    return {"gameobject_pool_members": members,
            "pool_templates": templates, "pool_pools": pools}


def build_creature_pool_rows(tables: dict, spawn_rows) -> tuple[list, list]:
    """``(members, pool_templates)`` for creatures: pools plus spawn groups."""
    members = build_pool_members(tables.get("pool_creature"),
                                 tables.get("pool_creature_template"), spawn_rows)
    group_members, group_templates = build_spawn_group_pools(
        tables, SPAWN_GROUP_CREATURE, spawn_rows)
    return merge_pool_members(members, group_members), group_templates


def insert_creature_pool_rows(con, rows, templates=()) -> int:
    from src.world import gameobject

    con.executescript(gameobject.CREATE_GAMEOBJECT_SQL)
    con.execute("DELETE FROM creature_pool_members")
    con.executemany("INSERT OR REPLACE INTO creature_pool_members(guid, pool, chance) "
                    "VALUES(?, ?, ?)", rows)
    con.executemany("INSERT OR REPLACE INTO pool_templates(entry, max_limit, description) "
                    "VALUES(?, ?, ?)", templates)
    return len(rows)


def import_pools(dump_path: str, db_path: str) -> dict[str, int]:
    """``--pools-only``: refresh creature and game object pools from the dump."""
    import sqlite3

    from src.world import gameobject

    started = time.time()
    text = wotlk_dump.read_dump(dump_path)
    tables = {t: wotlk_dump.rows(text, t)[1] for t in (
        "pool_creature", "pool_creature_template", "pool_gameobject",
        "pool_gameobject_template", "pool_template", "pool_pool", *SPAWN_GROUP_TABLES)}
    del text
    con = sqlite3.connect(db_path)
    try:
        con.executescript(gameobject.CREATE_GAMEOBJECT_SQL)
        creatures = con.execute("SELECT guid, entry FROM creature_spawns").fetchall()
        objects = con.execute("SELECT guid, entry FROM gameobject_spawns").fetchall()
        # Game objects first: their insert replaces pool_templates as a whole.
        counts = {"gameobject_pool_members": insert_gameobject_pool_rows(
            con, build_gameobject_pool_rows(tables, objects))}
        counts["creature_pool_members"] = insert_creature_pool_rows(
            con, *build_creature_pool_rows(tables, creatures))
        con.commit()
    finally:
        con.close()
    print(f"imported {counts['creature_pool_members']:,} pooled creatures and "
          f"{counts['gameobject_pool_members']:,} pooled game objects "
          f"in {time.time() - started:.1f}s")
    return counts


def insert_page_text_rows(con, raw_rows) -> int:
    """Replace ``page_text`` (books, plaques and readable items)."""
    rows = [(_sqlite_int(r.get("entry")), _text_or_empty(r.get("text")),
             _sqlite_int(r.get("next_page"))) for r in raw_rows or ()]
    con.execute("DELETE FROM page_text")
    con.executemany("INSERT OR REPLACE INTO page_text(entry, text, next_page) "
                    "VALUES(?, ?, ?)", rows)
    return len(rows)


def insert_gameobject_pool_rows(con, rows: dict) -> int:
    for table, columns in (("gameobject_pool_members", "guid, pool, chance"),
                           ("pool_templates", "entry, max_limit, description"),
                           ("pool_pools", "pool_id, mother_pool, chance")):
        if table == "pool_templates":
            # Keep the limits of creature spawn groups (written with the
            # creature pools); everything else is rewritten from the dump.
            con.execute("DELETE FROM pool_templates WHERE entry NOT IN "
                        "(SELECT pool FROM creature_pool_members WHERE pool >= ?)",
                        (SPAWN_GROUP_POOL_BASE,))
        else:
            con.execute(f"DELETE FROM {table}")
        con.executemany(f"INSERT OR REPLACE INTO {table}({columns}) VALUES(?, ?, ?)",
                        rows.get(table, ()))
    return len(rows.get("gameobject_pool_members", ()))


def build_gameobject_rows(tables: dict) -> tuple[list[tuple], list[tuple], dict]:
    """Turn the CMaNGOS game object tables into template and spawn rows.

    * ``gameobject_addon`` supplies the per-spawn animation progress and
      start state (``-1`` = the template default).
    * A spawn with ``id = 0`` takes its entry from ``gameobject_spawn_entry``
      (CMaNGOS picks one of the listed entries at random each spawn); the
      lowest entry is used so the import stays reproducible.
    * Like creatures, only normal-difficulty (``spawnMask & 1``) spawns are
      kept; spawns that are not in the default phase are kept too when
      ``phaseMask`` includes phase 1.
    """
    from src.world import gameobject

    template_rows = []
    known = set()
    for raw in tables.get("gameobject_template") or []:
        row = []
        for column in gameobject.TEMPLATE_COLUMNS:
            value = raw.get(_GO_TEMPLATE_DUMP[column])
            if column in _GO_TEXT_COLUMNS:
                row.append(_text_or_empty(value))
            elif column == "size":
                row.append(_sqlite_float(value) or 1.0)
            else:
                row.append(_sqlite_int(value))
        template_rows.append(tuple(row))
        known.add(row[0])

    addon = {_sqlite_int(r.get("guid")): r for r in tables.get("gameobject_addon") or []}
    spawn_entry: dict[int, int] = {}
    for r in tables.get("gameobject_spawn_entry") or []:
        guid, entry = _sqlite_int(r.get("guid")), _sqlite_int(r.get("entry"))
        if entry in known and (guid not in spawn_entry or entry < spawn_entry[guid]):
            spawn_entry[guid] = entry
    # Spawns in a spawn_group take their entry from spawn_group_entry.
    for guid, entry in resolve_spawn_entries(None, tables, SPAWN_GROUP_GAMEOBJECT,
                                             known).items():
        spawn_entry.setdefault(guid, entry)

    spawn_rows = []
    skipped = {"missing_template": 0, "phase": 0, "spawn_mask": 0}
    for raw in tables.get("gameobject") or []:
        guid = _sqlite_int(raw.get("guid"))
        entry = _sqlite_int(raw.get("id")) or spawn_entry.get(guid, 0)
        if entry not in known:
            skipped["missing_template"] += 1
            continue
        if _sqlite_int(raw.get("spawnMask")) & 1 == 0:
            skipped["spawn_mask"] += 1
            continue
        phase = _sqlite_int(raw.get("phaseMask"))
        if phase & 1 == 0:
            skipped["phase"] += 1
            continue
        extra = addon.get(guid) or {}
        spawn_rows.append((
            guid, entry, _sqlite_int(raw.get("map")), phase,
            _sqlite_float(raw.get("position_x")), _sqlite_float(raw.get("position_y")),
            _sqlite_float(raw.get("position_z")), _sqlite_float(raw.get("orientation")),
            *(_sqlite_float(raw.get(f"rotation{i}")) for i in range(4)),
            _sqlite_int(raw.get("spawntimesecsmin")),
            _sqlite_int(raw.get("spawntimesecsmax")),
            _sqlite_int(extra.get("animprogress"))
            if extra else gameobject.GO_ANIMPROGRESS_DEFAULT,
            _sqlite_int(extra.get("state")) if extra else -1,
        ))
    return template_rows, spawn_rows, skipped


def insert_gameobject_rows(con, template_rows, spawn_rows,
                           event_rows=(), loot_rows=()) -> dict[str, int]:
    """Replace the game object tables with the given rows."""
    from src.world import gameobject

    con.executescript(gameobject.CREATE_GAMEOBJECT_SQL)
    con.execute("DELETE FROM gameobject_templates")
    con.execute("DELETE FROM gameobject_spawns")
    con.execute("DELETE FROM gameobject_events")
    con.executemany("INSERT INTO gameobject_events(guid, event) VALUES(?, ?)",
                    list(event_rows))
    for table, columns, rows in (
        ("gameobject_templates", gameobject.TEMPLATE_COLUMNS, template_rows),
        ("gameobject_spawns", gameobject.SPAWN_COLUMNS, spawn_rows),
    ):
        con.executemany(
            f"INSERT INTO {table}({', '.join(columns)}) "
            f"VALUES({', '.join('?' for _ in columns)})",
            rows,
        )
    loot = insert_loot_table(con, "gameobject_loot_template", loot_rows)
    return {"gameobject_templates": len(template_rows),
            "gameobject_spawns": len(spawn_rows),
            "gameobject_events": len(event_rows),
            "gameobject_loot_template": loot}


def import_gameobjects(dump_path: str, db_path: str) -> dict[str, int]:
    """``--gameobjects-only``: refresh just the game object tables."""
    import sqlite3

    started = time.time()
    text = wotlk_dump.read_dump(dump_path)
    tables = read_gameobject_tables(text)
    del text
    template_rows, spawn_rows, skipped = build_gameobject_rows(tables)
    event_rows = build_gameobject_event_rows(tables, spawn_rows)
    con = sqlite3.connect(db_path)
    try:
        counts = insert_gameobject_rows(con, template_rows, spawn_rows, event_rows,
                                        tables.get("gameobject_loot_template") or ())
        counts["gameobject_pool_members"] = insert_gameobject_pool_rows(
            con, build_gameobject_pool_rows(tables, spawn_rows))
        counts["page_text"] = insert_page_text_rows(con, tables.get("page_text"))
        con.commit()
    finally:
        con.close()
    print(
        f"imported {counts['gameobject_templates']:,} game object templates and "
        f"{counts['gameobject_spawns']:,} spawns ({counts['gameobject_events']:,} "
        f"tied to world events, {counts['gameobject_pool_members']:,} pooled, "
        f"{counts['page_text']:,} pages, "
        f"{counts['gameobject_loot_template']:,} loot rows) "
        f"in {time.time() - started:.1f}s "
        f"(skipped {skipped['missing_template']:,} without a template, "
        f"{skipped['spawn_mask']:,} non-normal spawn mask, "
        f"{skipped['phase']:,} outside phase 1)"
    )
    return {**counts, **{f"skipped_{k}": v for k, v in skipped.items()}}


QUEST_RELATION_TABLES = (
    # (dump table, SQLite table, SQLite key column)
    ("creature_questrelation", "creature_quest_starters", "entry"),
    ("creature_involvedrelation", "creature_quest_enders", "entry"),
    ("gameobject_questrelation", "gameobject_quest_starters", "entry"),
    ("gameobject_involvedrelation", "gameobject_quest_enders", "entry"),
    ("areatrigger_involvedrelation", "areatrigger_quests", "trigger_id"),
)


def read_quest_tables(text: str) -> dict:
    """Pull ``quest_template`` and the quest relation tables out of a dump."""
    _, raw_quests = wotlk_dump.rows(text, "quest_template")
    tables = {"quest_template": raw_quests}
    for dump_table, _table, _key in QUEST_RELATION_TABLES:
        _, tables[dump_table] = wotlk_dump.rows(text, dump_table)
    return tables


def insert_quest_tables(con, tables: dict) -> dict[str, int]:
    """Replace the quest tables with the rows from :func:`read_quest_tables`.

    Only quests with a known template are linked to creatures, so a giver
    never offers a quest the server cannot describe.
    """
    from src.world import quests

    # World bank only: character quest logs live in data/characters.db.
    con.executescript(quests.CREATE_WORLD_QUEST_SQL)
    con.execute("DELETE FROM quest_templates")
    for _dump_table, table, _key in QUEST_RELATION_TABLES:
        con.execute(f"DELETE FROM {table}")

    columns = quests.QUEST_COLUMNS
    text_columns = {quests.column_name(c) for c in quests.TEXT_COLUMNS}
    float_columns = {quests.column_name(c) for c in quests.FLOAT_COLUMNS}
    rows = []
    for raw in tables.get("quest_template") or []:
        row = []
        for dump_column, column in zip(quests.QUEST_DUMP_COLUMNS, columns):
            value = raw.get(dump_column)
            if column in text_columns:
                row.append(_text_or_empty(value))
            elif column in float_columns:
                row.append(_sqlite_float(value))
            else:
                row.append(_sqlite_int(value))
        rows.append(row)
    con.executemany(
        f"INSERT OR REPLACE INTO quest_templates({', '.join(columns)}) "
        f"VALUES({', '.join('?' for _ in columns)})",
        rows,
    )
    known = {row[0] for row in rows}

    counts = {"quest_templates": len(rows)}
    for dump_table, table, key in QUEST_RELATION_TABLES:
        pairs = {
            (int(raw.get("id") or 0), int(raw.get("quest") or 0))
            for raw in tables.get(dump_table) or []
        }
        pairs = sorted((a, q) for a, q in pairs if a and q in known)
        con.executemany(
            f"INSERT OR REPLACE INTO {table}({key}, quest) VALUES(?, ?)", pairs)
        counts[table] = len(pairs)
    return counts


def import_quests(dump_path: str, db_path: str) -> dict[str, int]:
    """``--quests-only``: refresh just the quest tables of an existing DB."""
    import sqlite3

    from src.world.character_db import init_world_db

    started = time.time()
    text = wotlk_dump.read_dump(dump_path)
    tables = read_quest_tables(text)
    _, raw_items = wotlk_dump.rows(text, "item_template")
    del text
    init_world_db(db_path)                # adds item_templates.start_quest
    con = sqlite3.connect(db_path)
    try:
        counts = insert_quest_tables(con, tables)
        starters = [(_sqlite_int(r.get("startquest")), _sqlite_int(r.get("entry")))
                    for r in raw_items]
        con.executemany("UPDATE item_templates SET start_quest = ? WHERE entry = ?", starters)
        counts["quest_items"] = sum(1 for quest, _ in starters if quest)
        con.commit()
    finally:
        con.close()
    print(
        f"imported {counts['quest_templates']:,} quests, "
        f"{counts['creature_quest_starters']:,} quest starters, "
        f"{counts['creature_quest_enders']:,} quest enders, "
        f"{counts['gameobject_quest_starters']:,} object quest starters, "
        f"{counts['gameobject_quest_enders']:,} object quest enders, "
        f"{counts['quest_items']:,} quest-starting items, "
        f"{counts['areatrigger_quests']:,} exploration triggers "
        f"in {time.time() - started:.1f}s"
    )
    return counts


def report_start_zones(db_path: str, radius: float = 150.0) -> None:
    """Print how many visible spawns each playable race has after the import."""
    import sqlite3
    if not _START_POSITIONS:
        return
    con = sqlite3.connect(db_path)
    try:
        for (race, char_class), (map_id, zone, x, y, z, _o) in sorted(_START_POSITIONS.items()):
            if char_class != 1 and (race, 1) in _START_POSITIONS:
                continue
            # Mirrors creature.get_creature_spawns_near(): bounding box first, then
            # the exact 3D distance, and never a tooling creature.
            count = 0
            for sx, sy, sz in con.execute(
                "SELECT s.x, s.y, s.z FROM creature_spawns s"
                " JOIN creature_templates t ON t.entry = s.entry"
                " WHERE s.map = ? AND t.visible <> 0"
                " AND s.x BETWEEN ? AND ? AND s.y BETWEEN ? AND ?"
                " AND NOT EXISTS (SELECT 1 FROM creature_events e"
                " WHERE e.guid = s.guid AND e.event > 0)",
                (map_id, x - radius, x + radius, y - radius, y + radius),
            ):
                if (sx - x) ** 2 + (sy - y) ** 2 + (sz - z) ** 2 <= radius * radius:
                    count += 1
            print(f"  race {race:2d} class {char_class:2d} map {map_id:3d} zone {zone:5d}: "
                  f"{count:4d} spawns within {radius:.0f}y")
    finally:
        con.close()


def import_graveyards(dump_path: str, db_path: str) -> dict[str, int]:
    """``--graveyards-only``: refresh ``world_safe_locs``/ghost links."""
    import sqlite3

    from src.world import graveyard

    started = time.time()
    text = wotlk_dump.read_dump(dump_path)
    _, safe_rows = wotlk_dump.rows(text, "world_safe_locs")
    _, zone_rows = wotlk_dump.rows(text, "game_graveyard_zone")
    del text
    graveyard.init_graveyard_db(db_path)
    con = sqlite3.connect(db_path)
    try:
        counts = insert_graveyard_rows(con, safe_rows, zone_rows)
        con.commit()
    finally:
        con.close()
    print(
        f"imported {counts['graveyard_locations']:,} graveyard locations and "
        f"{counts['graveyard_zones']:,} zone links in {time.time() - started:.1f}s"
    )
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", help="CMaNGOS/TrinityCore world .sql (or .sql.gz) "
                                      "dump; defaults to the pinned download")
    parser.add_argument("--cache-dir",
                        help="where to cache the downloaded CMaNGOS dump "
                             "(default: data/cache)")
    parser.add_argument("--refresh-dump", action="store_true",
                        help="re-download the pinned CMaNGOS dump even when "
                             "the cached copy is valid")
    parser.add_argument("--db", help="target SQLite world database (default: config/config.yaml)")
    parser.add_argument("--combined", action="store_true",
                        help="keep the character tables inside the world database "
                             "(used by CI and the unit-test suite)")
    parser.add_argument("--rune-cost-dbc", help="path to the client's SpellRuneCost.dbc")
    parser.add_argument("--spell-duration-dbc",
                        help="path to the client's SpellDuration.dbc")
    parser.add_argument("--keep-existing", action="store_true",
                        help="do not clear the NPC tables before importing")
    parser.add_argument("--quests-only", action="store_true",
                        help="only (re)import quest_template and the quest "
                             "relation tables into an existing database")
    parser.add_argument("--vendors-only", action="store_true",
                        help="only refresh npc_vendor and item buy counts")
    parser.add_argument("--gameobjects-only", action="store_true",
                        help="only (re)import the game object templates and spawns")
    parser.add_argument("--spawn-entries-only", action="store_true",
                        help="only add the creature spawns stored with id 0 (entry "
                             "from creature_spawn_entry / spawn_group_entry)")
    parser.add_argument("--pools-only", action="store_true",
                        help="only refresh the creature and game object pools")
    parser.add_argument("--loot-only", action="store_true",
                        help="only re-import the creature/reference/game object "
                             "loot tables")
    parser.add_argument("--events-only", action="store_true",
                        help="only refresh which creature/object spawns belong "
                             "to world events")
    parser.add_argument("--graveyards-only", action="store_true",
                        help="only refresh world_safe_locs and graveyard links")
    parser.add_argument("--npc-text-only", action="store_true",
                        help="only refresh the gossip texts (npc_text and "
                             "npc_text_broadcast_text)")
    parser.add_argument("--scripts-only", action="store_true",
                        help="only refresh the DB scripts, script texts, "
                             "creature AI scripts and spell scripts")
    args = parser.parse_args()

    from src.common.config import Config

    config_path = os.path.join(root, "config", "config.yaml")
    if not os.path.exists(config_path):
        config_path = os.path.join(root, "config", "config.example.yaml")
    config = Config.load(config_path)
    config.resolve_database_paths(root)
    character_path = getattr(config.database, "character_path", "")

    db_path = args.db or config.database.world_path
    if args.combined:
        character_path = ""
    elif args.db:
        # A custom world path gets a sibling characters.db, not the one from
        # config/config.yaml.
        character_path = os.path.join(
            os.path.dirname(os.path.abspath(db_path)) or ".", "characters.db")
    dump_path = args.dump or download_dump(args.cache_dir, args.refresh_dump)

    if args.quests_only:
        import_quests(dump_path, db_path)
        return
    if args.vendors_only:
        import_vendors(dump_path, db_path)
        return
    if args.gameobjects_only:
        import_gameobjects(dump_path, db_path)
        return
    if args.events_only:
        import_events(dump_path, db_path)
        return
    if args.graveyards_only:
        import_graveyards(dump_path, db_path)
        return
    if args.loot_only:
        import_loot(dump_path, db_path)
        return
    if args.pools_only:
        import_pools(dump_path, db_path)
        return
    if args.spawn_entries_only:
        import_spawn_entries(dump_path, db_path)
        return
    if args.npc_text_only:
        import_npc_text(dump_path, db_path)
        return
    if args.scripts_only:
        import_scripts(dump_path, db_path)
        return

    import_world(dump_path, db_path, clear=not args.keep_existing,
                 rune_cost_dbc=args.rune_cost_dbc,
                 spell_duration_dbc=args.spell_duration_dbc)

    # The world bank is complete.  Make sure the separate character store
    # exists too, so a first-time checkout can start the server immediately.
    from src.world import databases
    from src.world.character_db import (configure as configure_character_db,
                                        init_split_databases)
    configure_character_db(db_path, character_path)
    if databases.is_split():
        init_split_databases(db_path, character_path)
        from src.world.quests import init_world_quest_db
        init_world_quest_db(db_path)
        print(f"character database ready: {character_path}")
    else:
        from src.world.character_db import init_character_db
        init_character_db(db_path)

    print(f"\nvisible spawns at each starting position ({os.path.abspath(db_path)}):")
    report_start_zones(db_path)


if __name__ == "__main__":
    main()
