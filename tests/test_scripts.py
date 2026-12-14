"""DB-script interpreter, dummy/script effects and scripted events."""
from __future__ import annotations

import asyncio
import sqlite3
import types

from src.common.config import AuthConfig, Config, DBConfig, LogConfig, WorldConfig
from src.protocol.opcodes import Opcodes
from src.world import character_db, creature, spells
from src.world import quests as Q
from src.world import scripts as script_data
from src.world.realmsocket import WorldSocket


class FakeWriter:
    def write(self, data):
        pass

    async def drain(self):
        pass

    def get_extra_info(self, name):
        return ("127.0.0.1", 12345)

    def close(self):
        pass

    async def wait_closed(self):
        pass

    def is_closing(self):
        return False


def _socket(tmp_path):
    db = str(tmp_path / "world.db")
    creature.init_creature_db(db)
    character_db.init_world_db(db)
    character_db.init_character_store(db)
    Q.init_quest_db(db)
    cfg = Config(
        authserver=AuthConfig(), worldserver=WorldConfig(client_data=""),
        database=DBConfig(auth_path=str(tmp_path / "auth.db"), world_path=db),
        logging=LogConfig(level="WARNING", log_dir=str(tmp_path / "logs"),
                          console=False),
    )
    sent = []
    peer_sent = []

    async def send_packet(opcode, payload=b""):
        sent.append((int(opcode), bytes(payload)))

    async def send_to_peers(opcode, payload=b""):
        peer_sent.append((int(opcode), bytes(payload)))

    socket = WorldSocket(asyncio.StreamReader(), FakeWriter(), cfg)
    socket.send_packet = send_packet
    socket.send_packet_to_peers = send_to_peers
    socket.in_world = True
    socket.player_guid = 1
    socket.character = {
        "guid": 1, "name": "Tester", "class": 8, "race": 1, "level": 10,
        "map": 0, "zone": 12, "x": 0.0, "y": 0.0, "z": 0.0,
        "health": 100, "max_health": 100, "power": 100, "max_power": 100,
        "inventory": {},
    }
    script_data.clear_caches()
    return socket, db, sent


def _add_spell(db, spell_id, **values):
    columns = {"id": spell_id}
    columns.update(values)
    con = sqlite3.connect(db)
    try:
        con.execute(
            f"INSERT OR REPLACE INTO spell_templates("
            f"{', '.join(columns)}) VALUES("
            f"{', '.join('?' for _ in columns)})",
            list(columns.values()))
        con.commit()
    finally:
        con.close()
    spells.clear_caches()


def _add_script(db, script_type, script_id, rows):
    con = sqlite3.connect(db)
    try:
        for step, row in enumerate(rows):
            con.execute(
                "INSERT OR REPLACE INTO dbscripts(script_type, id, step,"
                " delay, priority, command, datalong, datalong2, datalong3,"
                " dataint, dataint2, dataint3, dataint4, data_flags, x, y,"
                " z, o) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    int(script_type), int(script_id), step,
                    int(row.get("delay") or 0), int(row.get("priority") or 0),
                    int(row.get("command") or 0),
                    int(row.get("datalong") or 0),
                    int(row.get("datalong2") or 0),
                    int(row.get("datalong3") or 0),
                    int(row.get("dataint") or 0),
                    int(row.get("dataint2") or 0),
                    int(row.get("dataint3") or 0),
                    int(row.get("dataint4") or 0),
                    int(row.get("data_flags") or 0),
                    float(row.get("x") or 0.0),
                    float(row.get("y") or 0.0),
                    float(row.get("z") or 0.0),
                    float(row.get("o") or 0.0),
                ))
        con.commit()
    finally:
        con.close()
    script_data.clear_caches()


def _add_text(db, entry, content, kind=0):
    con = sqlite3.connect(db)
    try:
        con.execute(
            "INSERT OR REPLACE INTO script_texts(entry, content, type)"
            " VALUES(?,?,?)", (int(entry), content, int(kind)))
        con.commit()
    finally:
        con.close()
    script_data.clear_caches()


def _sounds(sent):
    import struct
    return [struct.unpack("<I", payload)[0]
            for opcode, payload in sent
            if opcode == Opcodes.SMSG_PLAY_SOUND]


def test_dummy_effect_runs_dbscript_talk_and_emote(tmp_path):
    async def flow():
        socket, db, sent = _socket(tmp_path)
        _add_spell(db, 9000, name="Dummy Test", effect1=3)
        _add_text(db, 7000, "The script speaks.")
        _add_script(db, script_data.SCRIPT_TYPE_SPELL, 9000, [
            {"command": script_data.SCRIPT_COMMAND_TALK, "dataint": 7000},
            {"command": script_data.SCRIPT_COMMAND_EMOTE, "datalong": 4},
            {"command": script_data.SCRIPT_COMMAND_PLAY_SOUND,
             "datalong": 1234},
        ])
        template = spells.get_spell_template(db, 9000)
        await socket._apply_spell_effects(None, template, 0)
        await asyncio.sleep(0.05)
        opcodes = [opcode for opcode, _payload in sent]
        assert Opcodes.SMSG_MESSAGECHAT in opcodes
        assert Opcodes.SMSG_EMOTE in opcodes
        assert _sounds(sent) == [1234]
        chat = next(payload for opcode, payload in sent
                    if opcode == Opcodes.SMSG_MESSAGECHAT)
        assert b"The script speaks." in chat

    asyncio.run(flow())


def test_script_effect_dispatches_and_terminate_stops_script(tmp_path):
    async def flow():
        socket, db, sent = _socket(tmp_path)
        _add_spell(db, 9001, name="Script Effect", effect1=77)
        _add_script(db, script_data.SCRIPT_TYPE_SPELL, 9001, [
            {"command": script_data.SCRIPT_COMMAND_PLAY_SOUND, "datalong": 1},
            {"command": script_data.SCRIPT_COMMAND_TERMINATE_SCRIPT},
            {"command": script_data.SCRIPT_COMMAND_PLAY_SOUND, "datalong": 2},
        ])
        template = spells.get_spell_template(db, 9001)
        await socket._apply_spell_effects(None, template, 0)
        await asyncio.sleep(0.05)
        assert _sounds(sent) == [1]

    asyncio.run(flow())


def test_send_event_effect_runs_event_script(tmp_path):
    async def flow():
        socket, db, sent = _socket(tmp_path)
        _add_spell(db, 9002, name="Send Event", effect1=61,
                   effect_misc_value1=4242)
        _add_script(db, script_data.SCRIPT_TYPE_EVENT, 4242, [
            {"command": script_data.SCRIPT_COMMAND_PLAY_SOUND, "datalong": 99},
        ])
        template = spells.get_spell_template(db, 9002)
        await socket._apply_spell_effects(None, template, 0)
        await asyncio.sleep(0.05)
        assert _sounds(sent) == [99]

    asyncio.run(flow())


def test_script_delays_are_absolute_and_ordered(tmp_path):
    async def flow():
        socket, db, sent = _socket(tmp_path)
        _add_script(db, script_data.SCRIPT_TYPE_RELAY, 50, [
            {"command": script_data.SCRIPT_COMMAND_PLAY_SOUND, "datalong": 1,
             "delay": 40},
            {"command": script_data.SCRIPT_COMMAND_PLAY_SOUND, "datalong": 2,
             "delay": 0},
            {"command": script_data.SCRIPT_COMMAND_PLAY_SOUND, "datalong": 3,
             "delay": 20},
        ])
        await socket._run_script(script_data.SCRIPT_TYPE_RELAY, 50, 0, 0)
        # Rows are sorted by delay on import; the hand-built rows here are
        # replayed in step order with absolute timing.
        assert _sounds(sent) == [1, 2, 3]

    asyncio.run(flow())


def test_hardcoded_dummy_casts_triggered_spell(tmp_path):
    async def flow():
        socket, db, _sent = _socket(tmp_path)
        _add_spell(db, 8063, name="Deviate Fish", effect1=3)
        casts = []

        async def cast_triggered(spell_id, target_guid):
            casts.append(int(spell_id))
        socket._cast_triggered = cast_triggered
        template = spells.get_spell_template(db, 8063)
        await socket._apply_spell_effects(None, template, 0)
        await asyncio.sleep(0.02)
        assert casts and casts[0] in (8064, 8065, 8066, 8067, 8068)

    asyncio.run(flow())


def test_extra_attacks_effect_swings_repeatedly(tmp_path):
    async def flow():
        socket, db, _sent = _socket(tmp_path)
        _add_spell(db, 9003, name="Extra Attacks", effect1=19,
                   effect_base_points1=1)
        spawn = {"guid": 5000, "entry": 5000, "x": 1.0, "y": 0.0,
                 "z": 0.0, "dead_since": 0, "npc_flags": 0,
                 "unit_flags": 0, "min_level": 1, "max_level": 1,
                 "current_health": 100, "max_health": 100,
                 "combat_reach": 0.0, "bounding_radius": 0.5,
                 "faction": 0, "name": "Dummy"}
        socket._get_creature_spawn = lambda low: (
            spawn if int(low) == 5000 else None)
        swings = []

        async def melee(weapon, target_guid, spawn_arg, **kwargs):
            swings.append(int(target_guid))
            return False
        socket._player_melee_attack = melee
        guid = socket._creature_object_guid(5000, 5000)
        template = spells.get_spell_template(db, 9003)
        await socket._apply_spell_effects(None, template, guid)
        assert len(swings) == 2

    asyncio.run(flow())


def test_leap_back_and_charge_dest_use_movement_helpers(tmp_path):
    async def flow():
        socket, db, _sent = _socket(tmp_path)
        _add_spell(db, 9004, name="Leap Back", effect1=138,
                   effect_misc_value1=150)
        knocks = []

        async def knock(target_guid, speed, school=1):
            knocks.append((int(target_guid), int(speed)))
        socket._apply_knockback = knock
        guid = socket._creature_object_guid(5000, 5000)
        await socket._apply_spell_effects(
            None, spells.get_spell_template(db, 9004), guid)
        assert knocks == [(guid, 150)]

        _add_spell(db, 9005, name="Charge Dest", effect1=149)
        teleports = []

        async def teleport(x, y, z, o):
            teleports.append((x, y, z, o))
        socket._teleport_nearby = teleport
        cast = types.SimpleNamespace(has_dest=True, x=5.0, y=6.0, z=7.0)
        await socket._apply_spell_effects(
            cast, spells.get_spell_template(db, 9005), 0)
        assert teleports == [(5.0, 6.0, 7.0, 0.0)]

    asyncio.run(flow())


def test_clear_and_fail_quest_effects_update_the_log(tmp_path):
    async def flow():
        socket, db, sent = _socket(tmp_path)
        _add_spell(db, 9006, name="Clear Quest", effect1=139,
                   effect_misc_value1=77)
        _add_spell(db, 9007, name="Fail Quest", effect1=147,
                   effect_misc_value1=78)
        socket._quest_log = {
            77: {"slot": 0, "status": 3, "explored": 0,
                 "counts": [0, 0, 0, 0]},
            78: {"slot": 1, "status": 3, "explored": 0,
                 "counts": [0, 0, 0, 0]},
        }
        saved = []

        async def save_quest(quest_id, state):
            saved.append((int(quest_id), int(state["status"])))
        socket._save_quest = save_quest
        socket._send_quest_slot = lambda *args, **kwargs: asyncio.sleep(0)
        socket._send_visible_questgiver_statuses = lambda: asyncio.sleep(0)
        socket._quest_take_items = lambda *args: asyncio.sleep(0)
        await socket._apply_spell_effects(
            None, spells.get_spell_template(db, 9006), 0)
        assert 77 not in socket._quest_log
        await socket._apply_spell_effects(
            None, spells.get_spell_template(db, 9007), 0)
        assert socket._quest_log[78]["status"] == 5
        assert saved == [(78, 5)]

    asyncio.run(flow())


def test_weapon_effect_is_a_noop_and_weapon_skill_still_learns(tmp_path):
    async def flow():
        socket, db, _sent = _socket(tmp_path)
        _add_spell(db, 9008, name="One-Handed Swords", effect1=25, effect2=60)
        applied = []

        async def proficiency(template):
            applied.append(int(template.id))
        socket._apply_trainer_proficiency = proficiency
        await socket._apply_spell_effects(
            None, spells.get_spell_template(db, 9008), 0)
        assert applied == [9008]

    asyncio.run(flow())
