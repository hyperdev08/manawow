"""Interpreter for the CMaNGOS ``dbscripts_on_*`` tables.

The worldserver keeps the same split CMaNGOS uses: the database stores an
ordered list of commands per ``(script type, script id)`` and this mixin runs
them.  Scripts are scheduled as background tasks so a delayed command never
blocks the packet handler that started the script.

Every command receives a source and a target object guid.  Which object each
one refers to depends on the script type (spell caster/target, creature
death/killer, game object/user, quest giver/player, ...).
"""
from __future__ import annotations

import asyncio
import math
import random
import struct
import time

from src.protocol.opcodes import Opcodes
from src.common.db_io import run_db_write
from src.world import character_db
from src.world import creature
from src.world import gameobject
from src.world import login_packets
from src.world import object_update
from src.world import quests as Q
from src.world import scripts as script_data
from src.world import update_fields as F

from .constants import SPELL_FAILED_INTERRUPTED

CHAT_MSG_MONSTER_SAY = 14
CHAT_MSG_MONSTER_YELL = 15
CHAT_MSG_MONSTER_EMOTE = 16


class ScriptsMixin:
    # ------------------------------------------------------------------
    # Scheduling
    # ------------------------------------------------------------------
    def _script_tasks(self) -> set:
        tasks = getattr(self, "_active_script_tasks", None)
        if tasks is None:
            tasks = set()
            self._active_script_tasks = tasks
        return tasks

    def _schedule_script(self, script_type: int, script_id: int,
                         source_guid: int = 0,
                         target_guid: int = 0) -> None:
        """Run one DB script in the background (never blocks the caller)."""
        if not script_id:
            return
        if not script_data.has_dbscript(
                self.config.database.world_path, script_type, script_id):
            return
        task = asyncio.ensure_future(self._run_script(
            script_type, script_id, source_guid, target_guid))
        tasks = self._script_tasks()
        tasks.add(task)

        def done(finished):
            tasks.discard(finished)
            try:
                finished.result()
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                self.log.warning(
                    f"Script {script_type}:{script_id} failed: {exc}")

        task.add_done_callback(done)

    async def _run_script(self, script_type: int, script_id: int,
                          source_guid: int = 0,
                          target_guid: int = 0) -> None:
        """Execute every row of one DB script, preserving absolute delays."""
        path = self.config.database.world_path
        rows = script_data.get_dbscripts(path, script_type, script_id)
        started = time.monotonic()
        for row in rows:
            delay = max(0, int(row.get("delay") or 0)) / 1000.0
            remaining = started + delay - time.monotonic()
            if remaining > 0:
                await asyncio.sleep(remaining)
            terminate = await self._execute_script_command(
                row, int(source_guid or 0), int(target_guid or 0))
            if terminate:
                break

    async def _run_spell_script(self, spell_id: int, caster_guid: int,
                                target_guid: int) -> None:
        """``ScriptsStart(SCRIPT_TYPE_SPELL, spellId, caster, target)``."""
        self._schedule_script(
            script_data.SCRIPT_TYPE_SPELL, int(spell_id),
            int(caster_guid or self.player_guid), int(target_guid or 0))

    # ------------------------------------------------------------------
    # Lookup helpers
    # ------------------------------------------------------------------
    def _script_player(self, guid: int):
        guid = int(guid or 0)
        if not guid:
            return None
        if self._is_player_guid(guid):
            return self
        if hasattr(self, "_peer_session_for_guid"):
            peer = self._peer_session_for_guid(guid)
            if peer is not None and peer.character:
                return peer
        return None

    def _script_overrides(self) -> dict:
        overrides = getattr(self, "_script_spawn_overrides", None)
        if overrides is None:
            overrides = {}
            self._script_spawn_overrides = overrides
        return overrides

    def _script_creature(self, guid: int):
        guid = int(guid or 0)
        if not guid or self._is_player_guid(guid):
            return None
        low = creature.creature_low_guid(guid)
        spawn = self._get_creature_spawn(low)
        if spawn is None:
            return None
        data = dict(spawn)
        data.update(self._script_overrides().get(int(low), {}))
        state = self._get_combat_state().get("aggro", {}).get(int(low))
        return int(low), data, state

    def _script_gameobject(self, guid: int):
        guid = int(guid or 0)
        if not guid or not gameobject.is_gameobject_guid(guid):
            return None
        low = gameobject.gameobject_low_guid(guid)
        return getattr(self, "_gameobject_spawn_cache", {}).get(low)

    def _script_name(self, guid: int) -> str:
        player = self._script_player(guid)
        if player is not None and player.character:
            return str(player.character.get("name", ""))
        creature_ref = self._script_creature(guid)
        if creature_ref is not None:
            return str(creature_ref[1].get("name", ""))
        go = self._script_gameobject(guid)
        if go is not None:
            return str(go.get("name", ""))
        return ""

    @staticmethod
    def _pick_value(row: dict, field: str, alternatives=()) -> int:
        values = [int(row.get(field) or 0)]
        values.extend(int(row.get(name) or 0) for name in alternatives)
        values = [value for value in values if value]
        return random.choice(values) if values else 0

    # ------------------------------------------------------------------
    # Command dispatch
    # ------------------------------------------------------------------
    async def _execute_script_command(self, row: dict, source_guid: int,
                                      target_guid: int) -> bool:
        """Run one command.  Returns ``True`` for ``TERMINATE_SCRIPT``."""
        flags = int(row.get("data_flags") or 0)
        if flags & script_data.SCRIPT_FLAG_REVERSE_DIRECTION:
            source_guid, target_guid = target_guid, source_guid
        if flags & script_data.SCRIPT_FLAG_SOURCE_TARGETS_SELF:
            target_guid = source_guid
        command = int(row.get("command") or 0)
        datalong = int(row.get("datalong") or 0)
        datalong2 = int(row.get("datalong2") or 0)
        datalong3 = int(row.get("datalong3") or 0)
        dataint = self._pick_value(row, "dataint",
                                   ("dataint2", "dataint3", "dataint4"))

        if command == script_data.SCRIPT_COMMAND_TALK:
            await self._script_talk(source_guid, dataint)
        elif command == script_data.SCRIPT_COMMAND_EMOTE:
            await self._script_emote(source_guid, datalong or dataint)
        elif command == script_data.SCRIPT_COMMAND_FIELD_SET:
            await self._script_set_field(source_guid, datalong, datalong2)
        elif command == script_data.SCRIPT_COMMAND_MOVE_TO:
            await self._script_move_to(
                source_guid, float(row.get("x") or 0.0),
                float(row.get("y") or 0.0), float(row.get("z") or 0.0),
                float(row.get("o") or 0.0))
        elif command in (script_data.SCRIPT_COMMAND_FLAG_SET,
                         script_data.SCRIPT_COMMAND_FLAG_REMOVE):
            await self._script_set_field(
                source_guid, datalong, datalong2,
                remove=command == script_data.SCRIPT_COMMAND_FLAG_REMOVE,
                flag=command == script_data.SCRIPT_COMMAND_FLAG_SET)
        elif command == script_data.SCRIPT_COMMAND_TELEPORT_TO:
            await self._script_teleport(
                target_guid or source_guid, datalong,
                float(row.get("x") or 0.0), float(row.get("y") or 0.0),
                float(row.get("z") or 0.0), float(row.get("o") or 0.0))
        elif command == script_data.SCRIPT_COMMAND_QUEST_EXPLORED:
            await self._script_quest_explored(
                target_guid or source_guid, datalong)
        elif command == script_data.SCRIPT_COMMAND_KILL_CREDIT:
            await self._script_kill_credit(
                target_guid or source_guid, datalong)
        elif command == script_data.SCRIPT_COMMAND_RESPAWN_GAMEOBJECT:
            await self._script_respawn_gameobject(
                target_guid or source_guid, datalong, datalong2)
        elif command == script_data.SCRIPT_COMMAND_TEMP_SPAWN_CREATURE:
            await self._script_spawn_creature(
                datalong, max(0, datalong2) * 1000, datalong3)
        elif command in (script_data.SCRIPT_COMMAND_OPEN_DOOR,
                         script_data.SCRIPT_COMMAND_CLOSE_DOOR):
            await self._script_door(
                target_guid or source_guid, datalong,
                open_door=command == script_data.SCRIPT_COMMAND_OPEN_DOOR)
        elif command == script_data.SCRIPT_COMMAND_ACTIVATE_OBJECT:
            await self._script_activate_gameobject(
                source_guid, target_guid or source_guid)
        elif command == script_data.SCRIPT_COMMAND_REMOVE_AURA:
            await self._script_remove_aura(target_guid or source_guid,
                                           datalong)
        elif command in (script_data.SCRIPT_COMMAND_CAST_SPELL,
                         script_data.SCRIPT_COMMAND_CAST_CUSTOM_SPELL):
            await self._script_cast(source_guid, target_guid, row, datalong)
        elif command == script_data.SCRIPT_COMMAND_PLAY_SOUND:
            await self._script_play_sound(datalong)
        elif command == script_data.SCRIPT_COMMAND_CREATE_ITEM:
            await self._script_create_item(
                target_guid or source_guid, datalong, max(1, datalong2))
        elif command == script_data.SCRIPT_COMMAND_DESPAWN_SELF:
            await self._script_despawn_self(target_guid or source_guid,
                                            datalong)
        elif command == script_data.SCRIPT_COMMAND_PLAY_MOVIE:
            player = self._script_player(target_guid or source_guid)
            if player is not None:
                await player.send_packet(
                    Opcodes.SMSG_TRIGGER_MOVIE,
                    struct.pack("<I", datalong & 0xFFFFFFFF))
        elif command == script_data.SCRIPT_COMMAND_SET_ACTIVEOBJECT:
            pass
        elif command == script_data.SCRIPT_COMMAND_SET_FACTION:
            await self._script_set_faction(source_guid, datalong)
        elif command == script_data.SCRIPT_COMMAND_MORPH:
            await self._script_morph(source_guid, datalong)
        elif command == script_data.SCRIPT_COMMAND_MOUNT:
            await self._script_mount(source_guid, datalong)
        elif command == script_data.SCRIPT_COMMAND_SET_RUN:
            await self._script_set_run(source_guid, datalong)
        elif command == script_data.SCRIPT_COMMAND_ATTACK_START:
            await self._script_attack_start(source_guid, target_guid)
        elif command == script_data.SCRIPT_COMMAND_STAND_STATE:
            await self._script_set_stand_state(source_guid, datalong)
        elif command == script_data.SCRIPT_COMMAND_MODIFY_NPC_FLAGS:
            await self._script_modify_flags(
                source_guid, datalong, datalong2, "npc_flags",
                F.UNIT_NPC_FLAGS)
        elif command == script_data.SCRIPT_COMMAND_MODIFY_UNIT_FLAGS:
            await self._script_modify_flags(
                source_guid, datalong, datalong2, "unit_flags",
                F.UNIT_FIELD_FLAGS)
        elif command == script_data.SCRIPT_COMMAND_SEND_TAXI_PATH:
            await self._script_send_taxi(source_guid, datalong)
        elif command == script_data.SCRIPT_COMMAND_TERMINATE_SCRIPT:
            return True
        elif command == script_data.SCRIPT_COMMAND_PAUSE_WAYPOINTS:
            pass
        elif command == script_data.SCRIPT_COMMAND_XP_USER:
            player = self._script_player(target_guid or source_guid)
            if player is not None and datalong and hasattr(
                    player, "_award_xp"):
                await player._award_xp(int(datalong), 0)
        elif command == script_data.SCRIPT_COMMAND_SET_FACING:
            await self._script_set_facing(source_guid, target_guid)
        elif command == script_data.SCRIPT_COMMAND_DESPAWN_GO:
            go = self._script_gameobject(target_guid or source_guid)
            if go is not None and hasattr(self, "_despawn_gameobject"):
                await self._despawn_gameobject(go)
        elif command == script_data.SCRIPT_COMMAND_RESPAWN:
            go = self._script_gameobject(target_guid or source_guid)
            if go is not None and hasattr(self, "_respawn_gameobject"):
                await self._respawn_gameobject(go)
        elif command == script_data.SCRIPT_COMMAND_RESET_GO:
            go = self._script_gameobject(target_guid or source_guid)
            if go is not None and hasattr(self, "_reset_gameobject"):
                await self._reset_gameobject(go)
        elif command == script_data.SCRIPT_COMMAND_START_RELAY_SCRIPT:
            self._schedule_script(
                script_data.SCRIPT_TYPE_RELAY, datalong,
                source_guid, target_guid)
        elif command == script_data.SCRIPT_COMMAND_INTERRUPT_SPELL:
            await self._script_interrupt(target_guid or source_guid)
        elif command == script_data.SCRIPT_COMMAND_SET_GOSSIP_MENU:
            await self._script_set_gossip_menu(source_guid, datalong)
        elif command == script_data.SCRIPT_COMMAND_SET_SHEATHE:
            pass
        elif command == script_data.SCRIPT_COMMAND_SET_STRING_ID:
            pass
        else:
            self.log.debug(
                f"Unhandled script command {command} "
                f"(type {row.get('script_type')}, id {row.get('id')})")
        return False

    # ------------------------------------------------------------------
    # Command implementations
    # ------------------------------------------------------------------
    async def _script_talk(self, source_guid: int, text_id: int) -> None:
        if not text_id:
            return
        text = script_data.get_script_text(
            self.config.database.world_path, int(text_id))
        if text is None or not text.get("content"):
            return
        message_type = {
            0: CHAT_MSG_MONSTER_SAY,
            1: CHAT_MSG_MONSTER_YELL,
            2: CHAT_MSG_MONSTER_EMOTE,
        }.get(int(text.get("type") or 0), CHAT_MSG_MONSTER_SAY)
        payload = login_packets.build_message_chat_payload(
            message_type, int(text.get("language") or 0),
            int(source_guid or self.player_guid),
            self._script_name(source_guid), 0, "",
            str(text["content"]))
        await self.send_packet(Opcodes.SMSG_MESSAGECHAT, payload)
        if hasattr(self, "send_packet_to_peers"):
            await self.send_packet_to_peers(
                Opcodes.SMSG_MESSAGECHAT, payload)
        sound = int(text.get("sound") or 0)
        if sound:
            await self._script_play_sound(sound)
        emote = int(text.get("emote") or 0)
        if emote:
            await self._script_emote(source_guid, emote)

    async def _script_emote(self, source_guid: int, emote_id: int) -> None:
        if not emote_id:
            return
        payload = login_packets.build_emote_payload(
            int(emote_id), int(source_guid or self.player_guid))
        await self.send_packet(Opcodes.SMSG_EMOTE, payload)
        if hasattr(self, "send_packet_to_peers"):
            await self.send_packet_to_peers(Opcodes.SMSG_EMOTE, payload)

    async def _script_play_sound(self, sound_id: int) -> None:
        if not sound_id:
            return
        payload = struct.pack("<I", int(sound_id) & 0xFFFFFFFF)
        await self.send_packet(Opcodes.SMSG_PLAY_SOUND, payload)
        if hasattr(self, "send_packet_to_peers"):
            await self.send_packet_to_peers(Opcodes.SMSG_PLAY_SOUND, payload)

    async def _script_set_field(self, guid: int, field: int, value: int,
                                remove: bool = False,
                                flag: bool = False) -> None:
        if not field:
            return
        player = self._script_player(guid)
        if player is not None:
            current = int(getattr(player, "_script_fields", {}).get(field, 0))
            if flag or remove:
                value = (current | value) if flag else (current & ~value)
            fields = getattr(player, "_script_fields", None)
            if fields is None:
                fields = {}
                player._script_fields = fields
            fields[int(field)] = value & 0xFFFFFFFF
            await player._send_player_fields({field: value & 0xFFFFFFFF})
            return
        creature_ref = self._script_creature(guid)
        if creature_ref is None:
            return
        low, spawn, _state = creature_ref
        if flag or remove:
            current = int(spawn.get("fields", {}).get(field, 0) or 0)
            value = (current | value) if flag else (current & ~value)
        await self._send_creature_fields(low, {field: value & 0xFFFFFFFF})

    async def _script_move_to(self, guid: int, x: float, y: float,
                              z: float, o: float) -> None:
        creature_ref = self._script_creature(guid)
        if creature_ref is None:
            return
        low, spawn, _state = creature_ref
        here = self._creature_position(low)
        distance = self._distance(here, (x, y, z))
        speed = max(0.5, float(spawn.get("speed_walk") or 2.5))
        duration_ms = max(1, int(distance / speed * 1000.0))
        idle = self._get_combat_state().setdefault("idle", {}).setdefault(
            int(low), {})
        idle["pos"] = (float(x), float(y), float(z))
        idle["kind"] = "idle"
        await self._send_creature_packet(
            int(low), Opcodes.SMSG_MONSTER_MOVE,
            object_update.build_monster_move_path(
                self._creature_object_guid(int(low), int(spawn["entry"])),
                here[0], here[1], here[2], o, [(float(x), float(y), float(z))],
                duration_ms=duration_ms, move_id=self._next_move_id()))

    async def _script_teleport(self, guid: int, map_id: int,
                               x: float, y: float, z: float, o: float) -> None:
        player = self._script_player(guid)
        if player is None or not player.character:
            return
        old_map = int(player.character.get("map", 0) or 0)
        map_id = int(map_id or old_map)
        zone = (int(player.character.get("zone", 0) or 0)
                if map_id == old_map else 0)
        if map_id == old_map and hasattr(player, "_teleport_nearby"):
            player.character["zone"] = zone
            await player._teleport_nearby(x, y, z, o)
            return
        player.character["map"] = map_id
        player.character["zone"] = zone
        player.character["x"], player.character["y"] = x, y
        player.character["z"], player.character["o"] = z, o
        await run_db_write(
            character_db.update_character_position,
            self.config.database.world_path, int(player.player_guid),
            x, y, z, o, map_id=map_id, zone=zone)
        await player.send_packet(
            Opcodes.SMSG_NEW_WORLD,
            login_packets.build_login_verify_world(player.character))
        player._repop_pending = True
        player.movement_info = None

    async def _script_quest_explored(self, guid: int, quest_id: int) -> None:
        player = self._script_player(guid)
        if player is None or not quest_id:
            return
        state = player._quest_log_map().get(int(quest_id))
        if state is None:
            return
        state["explored"] = 1
        await player._save_quest(int(quest_id), state)
        quest = Q.get_quest_template(
            self.config.database.world_path, int(quest_id))
        if quest is not None:
            await player._quest_check_complete(int(quest_id), quest, state)

    async def _script_kill_credit(self, guid: int, entry: int) -> None:
        player = self._script_player(guid)
        if player is None or not entry:
            return
        await player._quest_credit_kill_entry(int(entry), 0)

    async def _script_create_item(self, guid: int, item_entry: int,
                                  count: int) -> None:
        player = self._script_player(guid)
        if player is None or not item_entry:
            return
        if hasattr(player, "_quest_give_item"):
            await player._quest_give_item(int(item_entry), int(count))
            return
        changes = await run_db_write(
            character_db.add_item_to_inventory,
            self.config.database.world_path, int(player.player_guid),
            int(item_entry), int(count))
        if changes and hasattr(player, "_deliver_item_changes"):
            await player._deliver_item_changes(int(item_entry), changes)

    async def _script_spawn_creature(self, entry: int, duration_ms: int,
                                     path_id: int = 0) -> None:
        """``SCRIPT_COMMAND_TEMP_SPAWN_CREATURE``: a session-local guardian."""
        if not entry or not hasattr(self, "_build_summon_spawn"):
            return
        template = creature.get_creature_template(
            self.config.database.world_path, int(entry))
        if template is None:
            return
        low = self._next_summon_guid()
        x, y, z, o = self._summon_spawn_position()
        spawn = self._build_summon_spawn(template, low, x, y, z, o)
        self._summon_spawns()[low] = spawn
        self._creature_spawn_cache[low] = spawn
        self._visible_creatures[low] = creature.creature_guid(low, int(entry))
        state = self._summon_state(low)
        state.update({
            "expires": (None if duration_ms <= 0 else
                        time.monotonic() + duration_ms / 1000.0),
            "last_swing": 0.0,
            "moving_until": 0.0,
            "target": 0,
            "stationary": False,
            "is_pet": False,
            "duration_ms": int(duration_ms or 0),
        })
        packet = object_update.build_creature_update([spawn])
        if packet is not None:
            opcode, payload = packet
            await self.send_packet(opcode, payload)
            await self.send_packet_to_peers(opcode, payload)

    async def _script_respawn_gameobject(self, guid: int, go_guid: int,
                                         despawn_delay: int) -> None:
        go = (self._script_gameobject(go_guid) if go_guid else
              self._script_gameobject(guid))
        if go is not None and hasattr(self, "_respawn_gameobject"):
            await self._respawn_gameobject(go)

    async def _script_door(self, guid: int, go_guid: int,
                           open_door: bool) -> None:
        go = (self._script_gameobject(go_guid) if go_guid else
              self._script_gameobject(guid))
        if go is None or not hasattr(self, "_toggle_gameobject"):
            return
        if hasattr(self, "_go_state"):
            state = self._go_state(go)
            if open_door and state == gameobject.GAMEOBJECT_STATE_ACTIVE:
                return
            if not open_door and state == gameobject.GAMEOBJECT_STATE_READY:
                return
        await self._toggle_gameobject(go)

    async def _script_activate_gameobject(self, source_guid: int,
                                          go_guid: int) -> None:
        go = self._script_gameobject(go_guid)
        player = self._script_player(source_guid)
        if go is None:
            return
        if player is not None and hasattr(player, "_use_gameobject"):
            await player._use_gameobject(int(go["guid"]), go)
            return
        if hasattr(self, "_toggle_gameobject"):
            await self._toggle_gameobject(go)

    async def _script_remove_aura(self, guid: int, spell_id: int) -> None:
        if not spell_id:
            return
        player = self._script_player(guid)
        if player is not None:
            if hasattr(player, "_remove_player_aura_spell"):
                await player._remove_player_aura_spell(int(spell_id))
            return
        creature_ref = self._script_creature(guid)
        if creature_ref is not None and hasattr(
                self, "_remove_creature_aura_spell"):
            await self._remove_creature_aura_spell(
                creature_ref[0], int(spell_id))

    async def _script_cast(self, source_guid: int, target_guid: int,
                           row: dict, spell_id: int) -> None:
        choices = [int(spell_id or 0)]
        choices.extend(int(row.get(name) or 0)
                       for name in ("dataint", "dataint2", "dataint3",
                                    "dataint4"))
        choices = [choice for choice in choices if choice]
        if not choices:
            return
        spell_id = random.choice(choices)
        player = self._script_player(source_guid)
        if player is not None:
            await player._cast_triggered(
                int(spell_id), int(target_guid or player.player_guid))
            return
        creature_ref = self._script_creature(source_guid)
        if creature_ref is not None:
            low, spawn, state = creature_ref
            ai = state.get("ai") if state is not None else None
            if ai is not None and hasattr(self, "_cast_creature_triggered"):
                await self._cast_creature_triggered(
                    low, spawn, ai, int(spell_id),
                    int(target_guid or self.player_guid))
            elif hasattr(self, "_cast_triggered"):
                await self._cast_triggered(
                    int(spell_id), int(target_guid or self.player_guid))

    async def _script_despawn_self(self, guid: int, delay_ms: int) -> None:
        creature_ref = self._script_creature(guid)
        if creature_ref is None:
            return
        low, _spawn, _state = creature_ref
        if int(low) not in getattr(self, "_summoned_creatures", {}):
            return
        if delay_ms > 0:
            async def later():
                await asyncio.sleep(delay_ms / 1000.0)
                await self._dismiss_summon(int(low))

            task = asyncio.ensure_future(later())
            self._script_tasks().add(task)
            task.add_done_callback(self._script_tasks().discard)
            return
        await self._dismiss_summon(int(low))

    def _script_override(self, guid: int, key: str, value) -> None:
        creature_ref = self._script_creature(guid)
        if creature_ref is None:
            return
        low = creature_ref[0]
        self._script_overrides().setdefault(int(low), {})[key] = value

    async def _script_set_faction(self, guid: int, faction: int) -> None:
        creature_ref = self._script_creature(guid)
        if creature_ref is None:
            return
        low, _spawn, _state = creature_ref
        self._script_override(guid, "faction", int(faction))
        await self._send_creature_fields(
            low, {F.UNIT_FIELD_FACTIONTEMPLATE: int(faction)})

    async def _script_morph(self, guid: int, model_id: int) -> None:
        if not model_id:
            return
        creature_ref = self._script_creature(guid)
        if creature_ref is None:
            return
        low, _spawn, _state = creature_ref
        self._script_override(guid, "display_id1", int(model_id))
        await self._send_creature_fields(
            low, {F.UNIT_FIELD_DISPLAYID: int(model_id)})

    async def _script_mount(self, guid: int, model_id: int) -> None:
        creature_ref = self._script_creature(guid)
        if creature_ref is None:
            return
        low, _spawn, _state = creature_ref
        self._script_override(guid, "mount_display_id", int(model_id))
        await self._send_creature_fields(
            low, {F.UNIT_FIELD_MOUNTDISPLAYID: int(model_id)})

    async def _script_set_run(self, guid: int, run: int) -> None:
        self._script_override(guid, "speed_run", 7.0 if run else 2.5)

    async def _script_set_stand_state(self, guid: int, state: int) -> None:
        creature_ref = self._script_creature(guid)
        if creature_ref is None:
            return
        low, spawn, _state = creature_ref
        bytes1 = (int(spawn.get("bytes1", 0) or 0) & ~0xFF) | (
            int(state) & 0xFF)
        self._script_override(guid, "bytes1", bytes1)
        await self._send_creature_fields(low, {F.UNIT_FIELD_BYTES_1: bytes1})

    async def _script_modify_flags(self, guid: int, mask: int, mode: int,
                                   key: str, field: int) -> None:
        creature_ref = self._script_creature(guid)
        if creature_ref is None:
            return
        low, spawn, _state = creature_ref
        current = int(spawn.get(key, 0) or 0)
        if mode & 2:
            current ^= int(mask)
        elif mode & 1:
            current |= int(mask)
        else:
            current &= ~int(mask)
        self._script_override(guid, key, current)
        await self._send_creature_fields(low, {field: current})

    async def _script_send_taxi(self, guid: int, path_id: int) -> None:
        player = self._script_player(guid)
        if player is None or not path_id:
            return
        if hasattr(player, "_activate_taxi_path"):
            await player._activate_taxi_path(int(path_id))
        else:
            self.log.debug(f"No taxi path support for script path {path_id}")

    async def _script_set_facing(self, guid: int, target_guid: int) -> None:
        creature_ref = self._script_creature(guid)
        if creature_ref is None:
            return
        low, _spawn, _state = creature_ref
        target = None
        player = self._script_player(target_guid)
        if player is not None and player.character:
            target = (float(player.character.get("x", 0.0) or 0.0),
                      float(player.character.get("y", 0.0) or 0.0))
        elif self._script_creature(target_guid) is not None:
            position = self._creature_position(
                creature.creature_low_guid(int(target_guid)))
            target = (position[0], position[1])
        if target is None:
            return
        here = self._creature_position(low)
        facing = math.atan2(target[1] - here[1], target[0] - here[0])
        self._script_override(guid, "o", facing)
        await self._send_creature_packet(
            low, Opcodes.SMSG_MONSTER_MOVE,
            object_update.build_monster_face(
                self._creature_object_guid(low, int(creature_ref[1]["entry"])),
                here[0], here[1], here[2], facing, facing,
                move_id=self._next_move_id()))

    async def _script_attack_start(self, source_guid: int,
                                   target_guid: int) -> None:
        creature_ref = self._script_creature(source_guid)
        player = self._script_player(target_guid)
        if creature_ref is None or player is None:
            return
        low, _spawn, _state = creature_ref
        if hasattr(player, "_aggro_creature"):
            player._aggro_creature(low)

    async def _script_set_gossip_menu(self, guid: int, menu_id: int) -> None:
        self._script_override(guid, "gossip_menu_id", int(menu_id))

    async def _script_interrupt(self, guid: int) -> None:
        player = self._script_player(guid)
        if player is not None and hasattr(player, "_interrupt_player_cast"):
            await player._interrupt_player_cast(SPELL_FAILED_INTERRUPTED)
            return
        creature_ref = self._script_creature(guid)
        if creature_ref is None:
            return
        low, _spawn, state = creature_ref
        ai = state.get("ai") if state is not None else None
        if ai is not None:
            ai["cast"] = None
