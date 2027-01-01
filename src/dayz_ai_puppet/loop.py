"""Main see-think-act loop orchestrating all subsystems."""

from __future__ import annotations

import fcntl
import json
import logging
import math
import os
import time
from pathlib import Path
from typing import Any

from dayz_ai_puppet.agent.actions import ActionType
from dayz_ai_puppet.agent.kimi import DayZAgent
from dayz_ai_puppet.config import Settings
from dayz_ai_puppet.curriculum import CurriculumEngine, load_curriculum_stages, point_distance
from dayz_ai_puppet.input.controller import DayZInput
from dayz_ai_puppet.memory.experience import ExperienceMemory
from dayz_ai_puppet.navigation.gps import GPSNavigator, Landmark
from dayz_ai_puppet.reflexes.combat import CombatReflexes
from dayz_ai_puppet.server.state_client import ServerStateClient
from dayz_ai_puppet.vision.capture import DayZVision

log = logging.getLogger(__name__)


class DayZAILoop:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.vision = DayZVision(
            width=settings.capture_width,
            height=settings.capture_height,
            monitor=settings.capture_monitor,
            quality=settings.capture_quality,
            display=settings.x_display,
            window_name=settings.window_name,
        )
        self.input_ctrl = DayZInput(
            backend=settings.input_backend,
            display=settings.x_display,
            window_name=settings.window_name,
        )
        self.agent = DayZAgent(settings)
        self.memory = ExperienceMemory(path=settings.memory_path)
        self.navigator = GPSNavigator()
        self.reflexes = CombatReflexes(settings) if settings.reflex_enabled else None
        self.server = ServerStateClient(
            url=settings.server_state_url,
            fallback_file=settings.server_state_file,
            timeout=settings.server_state_timeout,
            max_age_s=settings.server_state_max_age_s,
        )
        self._running = False
        self._dead = False
        self._cmd_seq = 0
        self._tick_count = 0
        self._last_pos: tuple[float, float, float] | None = None
        self._target_bearing_deg: float = -1.0
        self._goal_cache: tuple[str, str] = (settings.agent_goal, settings.agent_extra_prompt)
        self._goal_cache_mtime: float = 0.0
        self._coach_cooldowns: dict[str, float] = {}
        self._last_look_cmd_time: float = 0.0
        self._look_since_last_move: bool = False
        self._last_bridge_payload: dict[str, Any] | None = None
        self._blank_streak = 0
        self.nav_target: Landmark | None = None
        if settings.nav_target_x != 0.0 or settings.nav_target_z != 0.0:
            self.nav_target = Landmark(
                settings.nav_target_name or "Custom Target",
                settings.nav_target_x,
                settings.nav_target_z,
                "custom",
            )
        elif settings.nav_target_name:
            found = self.navigator.find_landmark(settings.nav_target_name)
            if found:
                self.nav_target = found
                log.info("Navigating to %s at (%.0f, %.0f)", found.name, found.x, found.z)
            else:
                log.warning("Unknown nav_target_name %r", settings.nav_target_name)
        self.curriculum: CurriculumEngine | None = (
            CurriculumEngine(load_curriculum_stages(settings.curriculum_file))
            if settings.curriculum_enabled
            else None
        )
        self._curriculum_stage_label = ""
        self._curriculum_progress_text = ""
        self._curriculum_move_bearing: float | None = None
        self._shutdown_done = False

    def run(self) -> None:
        self._running = True
        if self.input_ctrl.focus_puppet_window():
            log.info("Focused puppet window %r", self.settings.window_name)
        log.info("DayZ AI Puppet loop started (tick=%.1fs)", self.settings.tick_rate)
        while self._running:
            try:
                self.tick()
            except KeyboardInterrupt:
                break
            except Exception:
                log.exception("tick error")
            elapsed = time.monotonic() - self._tick_start
            sleep_time = self.settings.tick_rate - elapsed
            if sleep_time > 0:
                time.sleep(sleep_time)
        self.shutdown()

    def tick(self) -> None:
        self._tick_start = time.monotonic()

        game_state_obj = self.server.get_state()
        if not getattr(game_state_obj, "connected", True):
            self.input_ctrl.emergency_stop()
            log.debug("no puppet client connected; skipping decision")
            return

        self._tick_count += 1
        state_dict = game_state_obj.to_dict()
        moved = 0.0
        if self._last_pos is not None:
            moved = math.sqrt(
                (game_state_obj.position[0] - self._last_pos[0]) ** 2
                + (game_state_obj.position[2] - self._last_pos[2]) ** 2
            )
        self._last_pos = tuple(game_state_obj.position)
        state_dict["moved_since_last_m"] = round(moved, 2)
        state_dict["water_ahead"] = game_state_obj.terrain_ahead_20 < 1.2
        nearby_lms = self.navigator.landmarks_within(game_state_obj.position, 4000.0)[:4]
        lm_parts = []
        for lm, d in nearby_lms:
            b = self.navigator.bearing(game_state_obj.position, (lm.x, 0.0, lm.z))
            lm_parts.append(f"{lm.name} ({int(d)}m {self._compass(b)})")
        if lm_parts:
            state_dict["nearby_landmarks_text"] = ", ".join(lm_parts)

        goal, extra_prompt = self._current_goal_and_prompt()
        self._curriculum_move_bearing = None
        curriculum_result = None
        if self.curriculum is not None:
            curriculum_result = self.curriculum.evaluate(game_state_obj, moved_m=moved)
            self._curriculum_stage_label = curriculum_result.stage_label
            self._curriculum_progress_text = curriculum_result.progress_text
            if curriculum_result.completed_stage is not None:
                pos = tuple(float(v) for v in game_state_obj.position)
                self.memory.record_success(
                    "curriculum",
                    pos,
                    details=(
                        f"Completed curriculum stage {curriculum_result.completed_stage.id}: "
                        f"{curriculum_result.completion_summary}"
                    ),
                )
            if not curriculum_result.completed_all:
                goal = curriculum_result.goal
                extra_prompt = curriculum_result.prompt
            state_dict["curriculum_stage"] = curriculum_result.stage_label
            state_dict["curriculum_progress"] = curriculum_result.progress_text
            stage = self.curriculum.current_stage
            if stage is not None and stage.kind == "reach_point":
                b = self.navigator.bearing(game_state_obj.position, (stage.x, 0.0, stage.z))
                dist = point_distance(game_state_obj, stage.x, stage.z)
                self._curriculum_move_bearing = b
                state_dict["curriculum_target_bearing_deg"] = round(b, 1)
                state_dict["curriculum_target_distance_m"] = round(dist, 1)
        state_dict["agent_goal"] = goal
        state_dict["agent_prompt"] = extra_prompt

        self._last_bridge_payload = None
        if game_state_obj.health <= 0:
            if self.settings.server_command_file:
                self._send_server_command("stop")
                self._write_audit_record(goal, game_state_obj, [], False)
            if not self._dead:
                self._dead = True
                self._handle_death(state_dict, "")
            return
        self._dead = False

        if (
            curriculum_result is not None
            and (curriculum_result.completed_all or curriculum_result.command is not None)
        ):
            if curriculum_result.command is not None:
                self._send_command_dict(curriculum_result.command)
            elif self.settings.server_command_file and self._coach_due(
                "curriculum_done_stop", 10.0
            ):
                self._send_server_command("stop")
            if self.settings.server_command_file:
                self._write_audit_record(goal, game_state_obj, [], False)
            if curriculum_result.completed_all:
                log.info("Curriculum complete: %s stages finished", len(self.curriculum.history))
                if self.settings.curriculum_stop_on_complete:
                    self._running = False
            return

        if self.nav_target is not None and self._curriculum_move_bearing is None:
            self._target_bearing_deg = self.navigator.bearing(
                game_state_obj.position, (self.nav_target.x, 0.0, self.nav_target.z)
            )
            state_dict["nav_target_name"] = self.nav_target.name
            state_dict["nav_bearing_deg"] = round(self._target_bearing_deg, 1)
            state_dict["nav_distance_m"] = round(
                self.navigator.distance(
                    game_state_obj.position, (self.nav_target.x, 0.0, self.nav_target.z)
                ),
                1,
            )
            state_dict["heading_error_deg"] = round(
                self._heading_error_to_target(game_state_obj), 1
            )

        if self.reflexes:
            reflex_action = self.reflexes.check(state_dict)
            if reflex_action is not None:
                self._execute_action(reflex_action)
                return

        planner_tick = self.agent.has_planner() and (
            self.settings.vision_every_n_ticks <= 0
            or self._tick_count % self.settings.vision_every_n_ticks != 0
        )
        screenshot_b64 = ""
        if not planner_tick:
            screenshot_b64 = self.vision.capture_base64()
            if getattr(self.vision, "last_capture_blank", False) is True:
                self._blank_streak += 1
                if self._blank_streak == 1:
                    log.warning("captured frame is black; skipping LLM call")
                elif self._blank_streak % 10 == 0:
                    log.error(
                        "vision blank for %d consecutive captures (window=%r display=%s); "
                        "spectator video stays down until a real window appears",
                        self._blank_streak,
                        self.settings.window_name,
                        self.settings.x_display,
                    )
                return
            self._blank_streak = 0

        lessons: list[str] = []
        if game_state_obj.position != (0.0, 0.0, 0.0):
            relevant = self.memory.get_relevant_lessons(game_state_obj.position, limit=3)
            lessons = [lesson.summary for lesson in relevant]

        actions = self.agent.decide(screenshot_b64, state_dict, lessons)
        log.info(
            "LLM actions=%s pos=%s hp=%.1f moved=%.1fm heading_err=%s",
            [(a.type.value, a.params) for a in actions],
            game_state_obj.position,
            game_state_obj.health,
            moved,
            state_dict.get("heading_error_deg"),
        )

        self._last_bridge_payload = None
        if not (self.settings.server_command_file and self._run_bridge_coach(game_state_obj)):
            for action in actions:
                self._execute_action(action)
        if self.settings.server_command_file:
            self._write_audit_record(
                goal, game_state_obj, actions, self._last_bridge_payload is not None
            )

    def shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self._running = False
        self.input_ctrl.emergency_stop()
        if self.settings.server_command_file:
            try:
                self._send_server_command("stop")
            except Exception:
                log.debug("failed to write stop command on shutdown", exc_info=True)
        driver = getattr(self.input_ctrl, "_driver", None)
        if driver is not None and hasattr(driver, "close"):
            driver.close()
        self.server.close()
        log.info("DayZ AI Puppet stopped")

    def _current_goal_and_prompt(self) -> tuple[str, str]:
        path = self.settings.agent_goal_file
        if path and os.path.exists(path):
            try:
                mtime = os.path.getmtime(path)
                if mtime != self._goal_cache_mtime:
                    raw = Path(path).read_text(encoding="utf-8").strip()
                    goal = self.settings.agent_goal
                    prompt = self.settings.agent_extra_prompt
                    if raw.startswith("{"):
                        data = json.loads(raw)
                        goal = data.get("goal", goal)
                        prompt = data.get("prompt", prompt)
                    elif raw:
                        goal = raw
                    self._goal_cache = (goal, prompt)
                    self._goal_cache_mtime = mtime
            except Exception as exc:
                log.debug("agent goal file read failed: %s", exc)
        return self._goal_cache

    @staticmethod
    def _compass(bearing_deg: float) -> str:
        labels = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
        idx = int((bearing_deg % 360.0 + 22.5) // 45.0) % 8
        return labels[idx]

    def _heading_error_to_target(self, game_state_obj: Any) -> float:
        if self.nav_target is None:
            return 0.0
        pos = game_state_obj.position
        d = game_state_obj.direction
        cur_bearing = (math.degrees(math.atan2(d[0], d[2])) % 360.0)
        tgt_bearing = self.navigator.bearing(pos, (self.nav_target.x, 0.0, self.nav_target.z))
        return (tgt_bearing - cur_bearing + 180.0) % 360.0 - 180.0

    def _nav_bridge_command(self, game_state_obj: Any) -> tuple[float, float]:
        err = self._heading_error_to_target(game_state_obj)
        if game_state_obj.position[1] < 2.0 or game_state_obj.terrain_ahead_20 < 1.2:
            yaw = max(60.0, min(120.0, err if abs(err) > 20.0 else 90.0))
            return 6.0, yaw
        if abs(err) > 15.0:
            yaw = max(-100.0, min(100.0, err * 0.8))
            return 15.0, yaw
        return 40.0, err

    _FOOD_CLASSES = {
        "Pear", "Apple", "Banana", "Orange", "Tomato", "Potato", "BellPepper", "PleurotusMushroom",
        "BakedBeansCan", "PeachesCan", "SpaghettiCan", "Lunchmeat", "SardinesCan", "TunaCan",
        "CannedPork", "Crackers", "ChocolateBar", "Rice",
    }
    _DRINK_CLASSES = {
        "SodaCan_Cola", "SodaCan_Pipsi", "SodaCan_Spite", "SodaCan_Kvass",
        "WaterBottle", "Canteen", "BottleVodka",
    }
    _MED_CLASSES = {
        "BandageDressing", "Bandage", "FirstAidKit", "EmergencyDressing", "Painkillers",
    }
    _WEAPON_CLASSES = {
        "KitchenKnife", "HuntingKnife", "CombatKnife", "Machete", "FirefighterAxe",
        "Crowbar", "Bat_Base", "NailedBaseballBat", "LugWrench", "Shovel", "Pickaxe",
    }

    def _coach_due(self, name: str, cooldown: float) -> bool:
        now = time.monotonic()
        if now - self._coach_cooldowns.get(name, 0.0) < cooldown:
            return False
        self._coach_cooldowns[name] = now
        return True

    def _run_bridge_coach(self, gs: Any) -> bool:
        """Critical survival reflexes in bridge mode. Returns True if a reflex action ran."""
        if not self.settings.bridge_coach_enabled:
            return False
        inv = set(gs.inventory)
        # 0. Active training target hunt (spawned zombie tracked by server mod)
        if gs.tracked_zombies_alive > 0 and self._coach_due("hunt_attack", 2.5):
            self._send_server_command("attack")
            log.info(
                "Coach reflex: attack tracked zombie (dist=%.1f hp=%.1f)",
                gs.tracked_target_dist,
                gs.tracked_target_hp,
            )
            return True

        # 1. Self-defense against close zombies
        for e in gs.nearby_entities:
            if str(e.get("type", "")).lower() == "zombie":
                dist = float(e.get("distance", 999.0))
                if dist <= 3.5 and self._coach_due("attack", 2.5):
                    if gs.stance != "stand":
                        self._send_server_command("stance", param="stand")
                    hands = (gs.hands_item or "").lower()
                    has_gun = any(
                        tok in hands for tok in ("m4a1", "ak", "rifle", "m16", "shotgun")
                    )
                    self._send_server_command("shoot" if has_gun and dist > 2.0 else "attack")
                    log.info("Coach reflex: attack zombie at %.1fm", dist)
                    return True
        # 2. Hunger and thirst
        if gs.energy < 320.0 and (inv & self._FOOD_CLASSES) and self._coach_due("eat", 12.0):
            self._send_server_command("eat")
            log.info("Coach reflex: eat food (energy=%.0f)", gs.energy)
            return True
        if gs.water < 320.0 and (inv & self._DRINK_CLASSES) and self._coach_due("drink", 12.0):
            self._send_server_command("drink")
            log.info("Coach reflex: drink (water=%.0f)", gs.water)
            return True
        # 3. Heal bleeding or low health
        if (
            (gs.bleeding or gs.health < 65.0)
            and (inv & self._MED_CLASSES)
            and self._coach_due("heal", 10.0)
        ):
            self._send_server_command("heal")
            log.info("Coach reflex: heal (hp=%.1f bleed=%s)", gs.health, gs.bleeding)
            return True
        # 4. Equip a weapon if hands empty and weapon owned
        has_weapon_inv = bool(inv & self._WEAPON_CLASSES) or any(
            tok in x.lower() for x in inv for tok in ("rifle", "m4", "ak")
        )
        hands_empty_or_food = not gs.hands_item or gs.hands_item in self._FOOD_CLASSES
        if has_weapon_inv and hands_empty_or_food and self._coach_due("equip", 20.0):
            self._send_server_command("equip")
            log.info("Coach reflex: equip weapon from inventory")
            return True
        return False

    def _write_audit_record(
        self, goal: str, gs: Any, actions: list[Any], executed_bridge: bool
    ) -> None:
        path = self.settings.decision_log_file
        if not path:
            return
        try:
            record = {
                "ts": round(time.time(), 3),
                "goal": goal,
                "pos": [round(float(x), 2) for x in gs.position],
                "health": round(float(gs.health), 2),
                "energy": round(float(gs.energy), 2),
                "water": round(float(gs.water), 2),
                "stance": gs.stance,
                "hands_item": gs.hands_item,
                "last_action_result": gs.last_action_result,
                "llm_actions": [(a.type.value, a.params) for a in actions],
                "coach_or_bridge": self._last_bridge_payload if executed_bridge else None,
            }
            if self._curriculum_stage_label:
                record["curriculum_stage"] = self._curriculum_stage_label
                record["curriculum_progress"] = self._curriculum_progress_text
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
        except Exception as exc:
            log.debug("audit log write failed: %s", exc)

    def _send_command_dict(self, cmd: dict[str, Any]) -> None:
        kwargs = {k: v for k, v in cmd.items() if k != "action"}
        self._send_server_command(str(cmd.get("action", "stop")), **kwargs)

    def _send_server_command(
        self,
        action_name: str,
        distance: float = 0.0,
        right: float = 0.0,
        yaw_delta: float = 0.0,
        param: str = "",
        heading_bearing: float = -1.0,
    ) -> None:
        self._cmd_seq = (self._cmd_seq % 2000000000) + 1
        payload = {
            "seq": self._cmd_seq,
            "action": action_name,
            "distance": round(float(distance), 3),
            "right": round(float(right), 3),
            "yaw_delta": round(float(yaw_delta), 3),
            "param": param,
            "heading_bearing": round(float(heading_bearing), 3),
        }
        path = Path(self.settings.server_command_file)
        tmp = path.with_suffix(path.suffix + ".tmp")
        self._last_bridge_payload = payload
        # flock on a sidecar: the viewer's rally writer takes the same lock so
        # read-modify-write cannot interleave with our atomic replace.
        lock_path = path.with_suffix(path.suffix + ".lock")
        with open(lock_path, "a+") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            tmp.replace(path)
            fcntl.flock(lf, fcntl.LOCK_UN)

    def _execute_action(self, action: Any) -> None:
        atype = action.type
        p = action.params

        if self.settings.server_command_file and atype in (
            ActionType.MOVE,
            ActionType.LOOK,
            ActionType.STOP,
            ActionType.RUN,
            ActionType.LOOT,
            ActionType.INTERACT,
            ActionType.EQUIP,
            ActionType.INVENTORY,
            ActionType.DROP,
            ActionType.STANCE,
            ActionType.CROUCH,
            ActionType.PRONE,
            ActionType.SHOOT,
            ActionType.ATTACK,
            ActionType.EAT,
            ActionType.DRINK,
            ActionType.HEAL,
        ):
            if atype == ActionType.STOP:
                self._send_server_command("stop")
            elif atype in (ActionType.LOOT, ActionType.INTERACT):
                self._send_server_command("loot", param=str(p.get("item", "")))
            elif atype in (ActionType.EQUIP, ActionType.INVENTORY):
                self._send_server_command("equip", param=str(p.get("item", "")))
            elif atype == ActionType.DROP:
                self._send_server_command("drop", param=str(p.get("item", "")))
            elif atype == ActionType.CROUCH:
                self._send_server_command("stance", param="crouch")
            elif atype == ActionType.PRONE:
                self._send_server_command("stance", param="prone")
            elif atype == ActionType.STANCE:
                sname = str(p.get("stance", p.get("value", "stand"))).lower()
                if sname not in ("stand", "crouch", "prone"):
                    sname = "stand"
                self._send_server_command("stance", param=sname)
            elif atype == ActionType.SHOOT:
                self._send_server_command("shoot")
            elif atype == ActionType.ATTACK:
                self._send_server_command("attack")
            elif atype == ActionType.EAT:
                self._send_server_command("eat")
            elif atype == ActionType.DRINK:
                self._send_server_command("drink")
            elif atype == ActionType.HEAL:
                self._send_server_command("heal")
            elif atype == ActionType.LOOK:
                now = time.monotonic()
                yaw_deg = max(-180.0, min(180.0, float(p.get("yaw", 0))))
                if now - self._last_look_cmd_time < 5.0 or self._look_since_last_move:
                    if self._curriculum_move_bearing is not None:
                        hb = self._curriculum_move_bearing
                    else:
                        hb = self._target_bearing_deg if self.nav_target is not None else -1.0
                    self._send_server_command("move", 12.0, 0.0, 0.0, "", hb)
                else:
                    self._send_server_command("look", 0.0, 0.0, yaw_deg)
                    self._last_look_cmd_time = now
                    self._look_since_last_move = True
            elif atype == ActionType.RUN:
                fwd = float(p.get("forward", 1.0) or 1.0)
                self._send_server_command(
                    "move", fwd * 2.0 * 5.5, float(p.get("right", 0)) * 11.0, 0.0
                )
            else:
                self._look_since_last_move = False
                duration = max(0.2, min(6.0, float(p.get("duration", 2.0))))
                speed = 5.0
                hb = -1.0
                if self._curriculum_move_bearing is not None and float(p.get("forward", 0)) >= 0.0:
                    hb = self._curriculum_move_bearing
                elif self.nav_target is not None and float(p.get("forward", 0)) >= 0.0:
                    hb = self._target_bearing_deg
                self._send_server_command(
                    "move",
                    float(p.get("forward", 0)) * duration * speed,
                    float(p.get("right", 0)) * duration * speed,
                    0.0,
                    "",
                    hb,
                )
            return

        if self.settings.server_command_file:
            log.debug("bridge mode: ignoring non-bridge action %s without OS input", atype.value)
            return

        if atype == ActionType.MOVE:
            duration = max(0.1, min(3.0, float(p.get("duration", 1.0))))
            self.input_ctrl.move_axis(
                forward=p.get("forward", 0),
                right=p.get("right", 0),
                duration=duration,
            )
        elif atype == ActionType.LOOK:
            self.input_ctrl.look(
                delta_x=int(p.get("yaw", 0)),
                delta_y=int(p.get("pitch", 0)),
            )
        elif atype == ActionType.INTERACT:
            self.input_ctrl.interact()
        elif atype == ActionType.INVENTORY:
            self.input_ctrl.toggle_inventory()
        elif atype == ActionType.SHOOT:
            self.input_ctrl.shoot(duration=p.get("duration", 0.1))
        elif atype == ActionType.CROUCH:
            self.input_ctrl.crouch()
        elif atype == ActionType.PRONE:
            self.input_ctrl.prone()
        elif atype == ActionType.RUN:
            self.input_ctrl.run_start()
        elif atype == ActionType.STOP:
            self.input_ctrl.emergency_stop()
        elif atype == ActionType.HEAL:
            self.input_ctrl.interact()

    def _handle_death(self, state: dict[str, Any], screenshot_b64: str) -> None:
        pos = state.get("position", (0, 0, 0))
        if isinstance(pos, list):
            pos = tuple(pos)
        self.memory.record_death(
            cause="unknown",
            position=pos,
            screenshot_b64=screenshot_b64,
            lesson_learned="Died here - avoid this area or approach differently",
        )
