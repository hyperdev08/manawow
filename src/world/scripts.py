"""DB-driven script data (CMaNGOS ``dbscripts_on_*`` tables)."""
from __future__ import annotations

from functools import lru_cache
import sqlite3
from typing import Dict, List, Optional

# ``ScriptMapType`` order from CMaNGOS ScriptMgrDefines.h.
SCRIPT_TYPE_QUEST_END = 0
SCRIPT_TYPE_QUEST_START = 1
SCRIPT_TYPE_SPELL = 2
SCRIPT_TYPE_GAMEOBJECT = 3
SCRIPT_TYPE_GAMEOBJECT_TEMPLATE = 4
SCRIPT_TYPE_EVENT = 5
SCRIPT_TYPE_GOSSIP = 6
SCRIPT_TYPE_CREATURE_DEATH = 7
SCRIPT_TYPE_CREATURE_MOVEMENT = 8
SCRIPT_TYPE_RELAY = 9

# ``ScriptCommand`` values used by the Python interpreter.
SCRIPT_COMMAND_TALK = 0
SCRIPT_COMMAND_EMOTE = 1
SCRIPT_COMMAND_FIELD_SET = 2
SCRIPT_COMMAND_MOVE_TO = 3
SCRIPT_COMMAND_FLAG_SET = 4
SCRIPT_COMMAND_FLAG_REMOVE = 5
SCRIPT_COMMAND_TELEPORT_TO = 6
SCRIPT_COMMAND_QUEST_EXPLORED = 7
SCRIPT_COMMAND_KILL_CREDIT = 8
SCRIPT_COMMAND_RESPAWN_GAMEOBJECT = 9
SCRIPT_COMMAND_TEMP_SPAWN_CREATURE = 10
SCRIPT_COMMAND_OPEN_DOOR = 11
SCRIPT_COMMAND_CLOSE_DOOR = 12
SCRIPT_COMMAND_ACTIVATE_OBJECT = 13
SCRIPT_COMMAND_REMOVE_AURA = 14
SCRIPT_COMMAND_CAST_SPELL = 15
SCRIPT_COMMAND_PLAY_SOUND = 16
SCRIPT_COMMAND_CREATE_ITEM = 17
SCRIPT_COMMAND_DESPAWN_SELF = 18
SCRIPT_COMMAND_PLAY_MOVIE = 19
SCRIPT_COMMAND_MOVEMENT = 20
SCRIPT_COMMAND_SET_ACTIVEOBJECT = 21
SCRIPT_COMMAND_SET_FACTION = 22
SCRIPT_COMMAND_MORPH = 23
SCRIPT_COMMAND_MOUNT = 24
SCRIPT_COMMAND_SET_RUN = 25
SCRIPT_COMMAND_ATTACK_START = 26
SCRIPT_COMMAND_GO_LOCK_STATE = 27
SCRIPT_COMMAND_STAND_STATE = 28
SCRIPT_COMMAND_MODIFY_NPC_FLAGS = 29
SCRIPT_COMMAND_SEND_TAXI_PATH = 30
SCRIPT_COMMAND_TERMINATE_SCRIPT = 31
SCRIPT_COMMAND_PAUSE_WAYPOINTS = 32
SCRIPT_COMMAND_XP_USER = 33
SCRIPT_COMMAND_TERMINATE_COND = 34
SCRIPT_COMMAND_SEND_AI_EVENT = 35
SCRIPT_COMMAND_SET_FACING = 36
SCRIPT_COMMAND_MOVE_DYNAMIC = 37
SCRIPT_COMMAND_SEND_MAIL = 38
SCRIPT_COMMAND_SET_HOVER = 39
SCRIPT_COMMAND_DESPAWN_GO = 40
SCRIPT_COMMAND_RESPAWN = 41
SCRIPT_COMMAND_SET_EQUIPMENT_SLOTS = 42
SCRIPT_COMMAND_RESET_GO = 43
SCRIPT_COMMAND_UPDATE_TEMPLATE = 44
SCRIPT_COMMAND_START_RELAY_SCRIPT = 45
SCRIPT_COMMAND_CAST_CUSTOM_SPELL = 46
SCRIPT_COMMAND_INTERRUPT_SPELL = 47
SCRIPT_COMMAND_MODIFY_UNIT_FLAGS = 48
SCRIPT_COMMAND_SET_DATA_64 = 49
SCRIPT_COMMAND_ZONE_PULSE = 50
SCRIPT_COMMAND_SPAWN_GROUP = 51
SCRIPT_COMMAND_SET_GOSSIP_MENU = 52
SCRIPT_COMMAND_SET_WORLDSTATE = 53
SCRIPT_COMMAND_SET_SHEATHE = 54
SCRIPT_COMMAND_SET_STRING_ID = 55

SCRIPT_FLAG_BUDDY_AS_TARGET = 0x001
SCRIPT_FLAG_REVERSE_DIRECTION = 0x002
SCRIPT_FLAG_SOURCE_TARGETS_SELF = 0x004
SCRIPT_FLAG_COMMAND_ADDITIONAL = 0x008

CREATE_SCRIPT_SQL = """
CREATE TABLE IF NOT EXISTS dbscripts(
  script_type INTEGER NOT NULL,
  id INTEGER NOT NULL,
  step INTEGER NOT NULL DEFAULT 0,
  delay INTEGER NOT NULL DEFAULT 0,
  priority INTEGER NOT NULL DEFAULT 0,
  command INTEGER NOT NULL DEFAULT 0,
  datalong INTEGER NOT NULL DEFAULT 0,
  datalong2 INTEGER NOT NULL DEFAULT 0,
  datalong3 INTEGER NOT NULL DEFAULT 0,
  buddy_entry INTEGER NOT NULL DEFAULT 0,
  search_radius INTEGER NOT NULL DEFAULT 0,
  data_flags INTEGER NOT NULL DEFAULT 0,
  dataint INTEGER NOT NULL DEFAULT 0,
  dataint2 INTEGER NOT NULL DEFAULT 0,
  dataint3 INTEGER NOT NULL DEFAULT 0,
  dataint4 INTEGER NOT NULL DEFAULT 0,
  datafloat REAL NOT NULL DEFAULT 0.0,
  x REAL NOT NULL DEFAULT 0.0,
  y REAL NOT NULL DEFAULT 0.0,
  z REAL NOT NULL DEFAULT 0.0,
  o REAL NOT NULL DEFAULT 0.0,
  speed REAL NOT NULL DEFAULT 0.0,
  condition_id INTEGER NOT NULL DEFAULT 0,
  comments TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(script_type, id, step)
);
CREATE INDEX IF NOT EXISTS idx_dbscripts_lookup
  ON dbscripts(script_type, id, step);

CREATE TABLE IF NOT EXISTS script_texts(
  entry INTEGER PRIMARY KEY,
  content TEXT NOT NULL DEFAULT '',
  sound INTEGER NOT NULL DEFAULT 0,
  type INTEGER NOT NULL DEFAULT 0,
  language INTEGER NOT NULL DEFAULT 0,
  emote INTEGER NOT NULL DEFAULT 0,
  broadcast_text_id INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS dbscript_random_templates(
  id INTEGER NOT NULL,
  type INTEGER NOT NULL DEFAULT 0,
  target_id INTEGER NOT NULL DEFAULT 0,
  chance INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(id, type, target_id)
);

CREATE TABLE IF NOT EXISTS creature_ai_scripts(
  id INTEGER PRIMARY KEY,
  creature_id INTEGER NOT NULL DEFAULT 0,
  event_type INTEGER NOT NULL DEFAULT 0,
  event_inverse_phase_mask INTEGER NOT NULL DEFAULT 0,
  event_chance INTEGER NOT NULL DEFAULT 100,
  event_flags INTEGER NOT NULL DEFAULT 0,
  event_param1 INTEGER NOT NULL DEFAULT 0,
  event_param2 INTEGER NOT NULL DEFAULT 0,
  event_param3 INTEGER NOT NULL DEFAULT 0,
  event_param4 INTEGER NOT NULL DEFAULT 0,
  event_param5 INTEGER NOT NULL DEFAULT 0,
  event_param6 INTEGER NOT NULL DEFAULT 0,
  action1_type INTEGER NOT NULL DEFAULT 0,
  action1_param1 INTEGER NOT NULL DEFAULT 0,
  action1_param2 INTEGER NOT NULL DEFAULT 0,
  action1_param3 INTEGER NOT NULL DEFAULT 0,
  action2_type INTEGER NOT NULL DEFAULT 0,
  action2_param1 INTEGER NOT NULL DEFAULT 0,
  action2_param2 INTEGER NOT NULL DEFAULT 0,
  action2_param3 INTEGER NOT NULL DEFAULT 0,
  action3_type INTEGER NOT NULL DEFAULT 0,
  action3_param1 INTEGER NOT NULL DEFAULT 0,
  action3_param2 INTEGER NOT NULL DEFAULT 0,
  action3_param3 INTEGER NOT NULL DEFAULT 0,
  comment TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_creature_ai_scripts_creature
  ON creature_ai_scripts(creature_id, event_type);

CREATE TABLE IF NOT EXISTS spell_scripts(
  spell_id INTEGER PRIMARY KEY,
  script_name TEXT NOT NULL DEFAULT ''
);
"""


def init_script_db(path: str) -> None:
    con = sqlite3.connect(path)
    try:
        con.executescript(CREATE_SCRIPT_SQL)
        con.commit()
    finally:
        con.close()


@lru_cache(maxsize=2048)
def _dbscripts_cached(path: str, script_type: int, script_id: int):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT * FROM dbscripts WHERE script_type = ? AND id = ?"
            " ORDER BY step", (int(script_type), int(script_id))
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        con.close()
    return tuple(dict(row) for row in rows)


def get_dbscripts(path: str, script_type: int,
                  script_id: int) -> List[dict]:
    return list(_dbscripts_cached(path, int(script_type), int(script_id)))


@lru_cache(maxsize=32)
def _script_ids_cached(path: str, script_type: int):
    con = sqlite3.connect(path)
    try:
        rows = con.execute(
            "SELECT DISTINCT id FROM dbscripts WHERE script_type = ?",
            (int(script_type),)
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        con.close()
    return frozenset(int(row[0]) for row in rows)


def has_dbscript(path: str, script_type: int, script_id: int) -> bool:
    """Cheap cached check so event hooks do not schedule empty scripts."""
    return int(script_id) in _script_ids_cached(path, int(script_type))


@lru_cache(maxsize=4096)
def _text_cached(path: str, entry: int):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        row = con.execute(
            "SELECT * FROM script_texts WHERE entry = ?", (int(entry),)
        ).fetchone()
    except sqlite3.OperationalError:
        row = None
    finally:
        con.close()
    return dict(row) if row is not None else None


def get_script_text(path: str, entry: int) -> Optional[dict]:
    return _text_cached(path, int(entry))


@lru_cache(maxsize=1024)
def _random_cached(path: str, template_id: int):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT * FROM dbscript_random_templates WHERE id = ?"
            " ORDER BY chance DESC, target_id", (int(template_id),)
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        con.close()
    return tuple(dict(row) for row in rows)


def get_random_template(path: str, template_id: int) -> List[dict]:
    return list(_random_cached(path, int(template_id)))


@lru_cache(maxsize=1024)
def _ai_scripts_cached(path: str, creature_entry: int, event_type: int):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT * FROM creature_ai_scripts"
            " WHERE creature_id = ? AND event_type = ? ORDER BY id",
            (int(creature_entry), int(event_type))
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        con.close()
    return tuple(dict(row) for row in rows)


def get_creature_ai_scripts(path: str, creature_entry: int,
                            event_type: int) -> List[dict]:
    return list(_ai_scripts_cached(path, int(creature_entry), int(event_type)))


@lru_cache(maxsize=1024)
def _spell_script_cached(path: str, spell_id: int):
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        row = con.execute(
            "SELECT script_name FROM spell_scripts WHERE spell_id = ?",
            (int(spell_id),)
        ).fetchone()
    except sqlite3.OperationalError:
        row = None
    finally:
        con.close()
    return str(row["script_name"]) if row is not None else ""


def get_spell_script_name(path: str, spell_id: int) -> str:
    """The CMaNGOS ``spell_scripts`` named handler for ``spell_id``."""
    return _spell_script_cached(path, int(spell_id))


def clear_caches() -> None:
    for cached in (_dbscripts_cached, _text_cached, _random_cached,
                   _ai_scripts_cached, _spell_script_cached,
                   _script_ids_cached):
        cached.cache_clear()
