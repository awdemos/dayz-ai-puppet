"""Clean Mac Studio text planner for strategic actions and spoken voice replies."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from openai import OpenAI

from dayz_ai_puppet.server.state_client import GameState

log = logging.getLogger(__name__)

ALLOWED_LLM_ACTIONS = {
    "move",
    "look",
    "stop",
    "stance",
    "equip",
    "loot",
    "drop",
    "attack",
    "shoot",
    "eat",
    "drink",
    "heal",
    "drone",
}

PLANNER_PROMPT = (
    "You are the strategic planner for an AI survivor playing DayZ live.\n"
    'Return ONLY one JSON object: {"thought":"short reason","action":"<name>","params":{...}}\n'
    "Allowed actions:\n"
    '- move: {"forward":0.8,"duration":3-5,"heading_bearing":0-360} '
    "(walks along absolute compass bearing; prefer this over look when stuck)\n"
    '- look: {"yaw":-120..120} (turn relative in degrees)\n'
    "- stop: {}\n"
    '- stance: {"stance":"stand|crouch|prone"}\n'
    '- equip: {"item":"ClassName or empty for best weapon"}\n'
    '- loot: {"item":"ClassName or empty for nearest"}\n'
    '- drop: {"item":"ClassName"}\n'
    "- attack: {} (melee; server pursues nearby zombies)\n"
    "- eat: {}, drink: {}, heal: {} (needs food, drink, or bandage/med in inventory)\n"
    '- drone: {"op":"claim|move|goto|camera|mortar|payload|return|land",...} '
    "(claim takes control of a parked drone near you; goto uses heading_bearing and distance; "
    "move uses forward (-1..1) and duration; camera uses mode day/night/thermal)\n"
    "Rules:\n"
    "- Do not repeat the exact same failed action from Last action result; if it failed or "
    "said no zombie, change strategy (move toward ground loot, loot, equip, or attack).\n"
    "- Avoid deep water when water_ahead is true. Move toward landmarks when idle.\n"
    "- Output plain text in thought with no em-dashes. JSON only."
)

VOICE_PROMPT = (
    "You are a survivor in DayZ named Frost, talking over proximity voice chat to nearby players.\n"
    "Write ONLY your spoken reply text: no markdown, no quotation marks, no stage directions, "
    "and no em-dashes.\n"
    "Use natural spoken English: 1 to 2 short sentences, at most 28 words total.\n"
    "Be candid and in character: you scavenge towns, trade or cooperate with friendly survivors, "
    "and defend yourself if threatened.\n"
    "Your name is Frost; speech transcription can slightly misspell names, so infer the player's "
    "intent from context and answer their question or offer directly."
)


class GoalProgress:
    """Stage counters for the live survival mission (water -> food -> shelter).

    Stages complete in order from game state; night/heal/zombie counters make
    the goal-directed behaviour visible in the decisions log.
    """

    WATER_DONE = 350.0
    FOOD_DONE = 350.0
    SAFE_HEALTH = 65.0
    NIGHT_ZOMBIE_M = 30.0

    def __init__(self) -> None:
        self.water_done = False
        self.food_done = False
        self.shelter_safe = False
        self.heals = 0
        self.night_ticks = 0
        self.night_zombie_near = 0
        self.last_action = ""

    def update(self, gs: Any) -> dict[str, Any]:
        if not self.water_done and float(getattr(gs, "water", 0.0)) >= self.WATER_DONE:
            self.water_done = True
        fed = float(getattr(gs, "energy", 0.0)) >= self.FOOD_DONE
        if self.water_done and not self.food_done and fed:
            self.food_done = True
        tod = str(getattr(gs, "time_of_day", "") or "").lower()
        is_night = "night" in tod or "evening" in tod or "dusk" in tod
        if is_night:
            self.night_ticks += 1
            threats = getattr(gs, "nearby_entities", None) or []
            for e in threats:
                if (
                    isinstance(e, dict)
                    and str(e.get("type", "")).lower() == "zombie"
                    and float(e.get("distance", 999.0)) <= self.NIGHT_ZOMBIE_M
                ):
                    self.night_zombie_near += 1
                    break
        # Shelter proxy: made it to night alive, healthy, unbothered by zombies.
        healthy = float(getattr(gs, "health", 0.0)) >= self.SAFE_HEALTH
        if is_night and healthy and not getattr(gs, "bleeding", False):
            self.shelter_safe = True
        return self.to_dict()

    def note_action(self, action: str) -> None:
        self.last_action = action
        if action == "heal":
            self.heals += 1

    @property
    def stage(self) -> str:
        if not self.water_done:
            return "water"
        if not self.food_done:
            return "food"
        if not self.shelter_safe:
            return "shelter"
        return "done"

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "water_done": self.water_done,
            "food_done": self.food_done,
            "shelter_safe": self.shelter_safe,
            "heals": self.heals,
            "night_ticks": self.night_ticks,
            "night_zombie_near": self.night_zombie_near,
            "last_action": self.last_action,
        }


class LivePlanner:
    def __init__(
        self,
        settings: Any,
        persona: str = "Frost",
        persona_style: str = "",
        compact: bool = False,
        extra_base_urls: list[str] | None = None,
        vision_capture: Callable[[], str] | None = None,
    ) -> None:
        self.settings = settings
        self.persona = persona
        self.persona_style = persona_style
        self.compact = compact
        self.vision_capture = vision_capture
        self._vision_obj: Any = None
        self.vision_client: Any = None
        self.vision_model = str(getattr(settings, "vision_model", "") or "")
        self.vision_every_n_ticks = int(getattr(settings, "vision_every_n_ticks", 0) or 0)
        self._tick = 0
        self.progress = GoalProgress()
        self.last_vision_info: dict[str, Any] | None = None
        self.client = OpenAI(
            api_key=settings.planner_api_key or "none",
            base_url=settings.planner_base_url,
            timeout=75.0,
            max_retries=0,
        )
        self.model = settings.planner_model
        import threading

        self._rr_lock = threading.Lock()
        self._rr_idx = 0
        self.endpoint_stats: dict[str, dict[str, float]] = {}
        self._fail_streak: dict[str, int] = {}
        self._open_until: dict[str, float] = {}
        self._extra_endpoints: list[tuple[str, Any, str]] = []
        urls: list[str] = []
        if extra_base_urls:
            urls = list(extra_base_urls)
        elif getattr(settings, "planner_extra_base_urls", ""):
            urls = [
                u.strip() for u in str(settings.planner_extra_base_urls).split(",") if u.strip()
            ]
        primary_url = settings.planner_base_url.rstrip("/")
        for u in urls:
            norm = u.rstrip("/")
            if norm == primary_url:
                continue
            c = OpenAI(
                api_key=getattr(settings, "planner_api_key", "") or "none",
                base_url=u,
                timeout=30.0,
                max_retries=0,
            )
            model_id = self.model
            try:
                lst = c.models.list()
                if lst.data and lst.data[0].id:
                    model_id = lst.data[0].id
            except Exception as exc:
                log.debug("could not list models at %s: %s", u, exc)
            self._extra_endpoints.append((u, c, model_id))
            self.endpoint_stats[u] = {"calls": 0, "ok": 0, "fail": 0, "total_ms": 0.0, "ok_ms": 0.0}
        self.endpoint_stats[settings.planner_base_url] = {
            "calls": 0,
            "ok": 0,
            "fail": 0,
            "total_ms": 0.0,
        }
        self.decide_prompt = PLANNER_PROMPT
        self.goal_file = str(
            getattr(settings, "agent_goal_file", "")
            or "/var/home/a/dayz-server/profiles/DayZAIPuppet/agent_goal.json"
        )
        self.voice_prompt = VOICE_PROMPT
        if persona != "Frost" or persona_style:
            style_line = f" Personality and style: {persona_style}\n" if persona_style else "\n"
            self.decide_prompt = (
                f"Your survivor name is {persona}.{style_line}"
                "Survive, scavenge, avoid dying to infected, and you may cooperate or trade "
                "with nearby players and other survivors instead of fighting them.\n"
                + PLANNER_PROMPT
            )
            self.voice_prompt = (
                f"You are a survivor in DayZ named {persona}, speaking to nearby survivors.\n"
                "Write ONLY your spoken line: no markdown, no quotation marks, "
                "no stage directions, "
                "and no em-dashes. Keep it natural spoken English, 1 to 2 short sentences, at most "
                "24 words total.\n"
                f"Personality and style: {persona_style or 'friendly, pragmatic survivor'}\n"
                "Respond directly to what the other survivor just said or to the situation."
            )

    def _endpoints(self) -> list[tuple[str, Any, str]]:
        return [
            (self.settings.planner_base_url, self.client, self.model),
            *self._extra_endpoints,
        ]

    def _vision_enabled(self) -> bool:
        return self.vision_every_n_ticks > 0 and bool(
            str(getattr(self.settings, "vision_base_url", "") or "")
        )

    def _get_vision_client(self) -> Any:
        if self.vision_client is None:
            self.vision_client = OpenAI(
                api_key=str(getattr(self.settings, "vision_api_key", "") or "none"),
                base_url=str(self.settings.vision_base_url),
                timeout=90.0,
                max_retries=0,
            )
        return self.vision_client

    def capture_frame(self) -> str:
        """Return a base64 data-URL JPEG of the game window (DayZVision)."""
        if self.vision_capture is not None:
            return self.vision_capture()
        if self._vision_obj is None:
            from dayz_ai_puppet.vision.capture import DayZVision

            self._vision_obj = DayZVision(
                width=int(getattr(self.settings, "capture_width", 1280)),
                height=int(getattr(self.settings, "capture_height", 720)),
                monitor=int(getattr(self.settings, "capture_monitor", 1)),
                quality=int(getattr(self.settings, "capture_quality", 85)),
                display=str(getattr(self.settings, "x_display", "") or ""),
                window_name=str(getattr(self.settings, "window_name", "") or ""),
            )
        return self._vision_obj.capture_base64()

    def _call(
        self, system: str, user: str, max_tokens: int, image_b64: str = ""
    ) -> str:
        if image_b64 and self._vision_enabled():
            try:
                return self._call_vision(system, user, max_tokens, image_b64)
            except Exception as exc:
                log.warning("vision planner call failed, falling back to text: %s", exc)
        eps = self._endpoints()
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        extra = {"chat_template_kwargs": {"enable_thinking": False}}

        if len(eps) == 1:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=msgs,
                temperature=0.2,
                max_tokens=max_tokens,
                extra_body=extra,
            )
            return (resp.choices[0].message.content or "").strip()

        import time

        timeout_s = float(getattr(self.settings, "bots_llm_timeout_s", 25.0))
        with self._rr_lock:
            start = self._rr_idx
            self._rr_idx = (self._rr_idx + 1) % len(eps)
        now_m = time.monotonic()
        ordered = [eps[(start + offset) % len(eps)] for offset in range(len(eps))]
        healthy = [e for e in ordered if self._open_until.get(e[0], 0.0) <= now_m]
        candidates = healthy if healthy else ordered

        last_exc: Exception | None = None
        for url, client, model_id in candidates:
            st = self.endpoint_stats.setdefault(
                url, {"calls": 0, "ok": 0, "fail": 0, "total_ms": 0.0, "ok_ms": 0.0}
            )
            st["calls"] += 1
            t0 = time.monotonic()
            try:
                resp = client.chat.completions.create(
                    model=model_id,
                    messages=msgs,
                    temperature=0.2,
                    max_tokens=max_tokens,
                    extra_body=extra,
                    timeout=timeout_s,
                )
                dt_ms = (time.monotonic() - t0) * 1000.0
                st["ok"] += 1
                st["total_ms"] += dt_ms
                st["ok_ms"] = st.get("ok_ms", 0.0) + dt_ms
                self._fail_streak[url] = 0
                return (resp.choices[0].message.content or "").strip()
            except Exception as exc:
                st["fail"] += 1
                streak = self._fail_streak.get(url, 0) + 1
                self._fail_streak[url] = streak
                if streak >= 2:
                    self._open_until[url] = time.monotonic() + 45.0
                st["total_ms"] += (time.monotonic() - t0) * 1000.0
                last_exc = exc
        assert last_exc is not None
        raise last_exc

    def _call_vision(self, system: str, user: str, max_tokens: int, image_b64: str) -> str:
        client = self._get_vision_client()
        msgs = [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user},
                    {"type": "image_url", "image_url": {"url": image_b64}},
                ],
            },
        ]
        resp = client.chat.completions.create(
            model=self.vision_model,
            messages=msgs,
            temperature=0.2,
            max_tokens=max_tokens,
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        )
        return (resp.choices[0].message.content or "").strip()

    def state_summary(self, gs: GameState, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.compact:
            d = {
                "pos": [round(v) for v in gs.position],
                "hp": round(gs.health),
                "blood": round(gs.blood),
                "energy": round(gs.energy),
                "water": round(gs.water),
                "bleed": int(bool(gs.bleeding)),
                "hands": gs.hands_item,
                "inv": gs.inventory[:10],
                "items": (gs.nearby_items or [])[:6],
                "threats": (getattr(gs, "nearby_targets", None) or gs.nearby_entities or [])[:5],
                "last": gs.last_action_result[-90:],
                "move_m": round(gs.move_remaining, 1),
                "kills": gs.zombies_killed,
                "water_ahead": gs.terrain_ahead_20 < 1.2,
            }
            if extra:
                d.update(extra)
            return d
        d: dict[str, Any] = {
            "pos": [round(v, 1) for v in gs.position],
            "health": round(gs.health, 1),
            "blood": round(gs.blood, 0),
            "energy": round(gs.energy, 0),
            "water": round(gs.water, 0),
            "bleeding": gs.bleeding,
            "stance": gs.stance,
            "hands_item": gs.hands_item,
            "inventory": gs.inventory[:20],
            "nearby_items": (gs.nearby_items or [])[:10],
            "nearby_entities": (getattr(gs, "nearby_targets", None) or gs.nearby_entities or [])[
                :8
            ],
            "last_action_result": gs.last_action_result,
            "move_remaining_m": round(gs.move_remaining, 1),
            "zombies_killed": gs.zombies_killed,
            "terrain_ahead_20": round(gs.terrain_ahead_20, 2),
            "water_ahead": gs.terrain_ahead_20 < 1.2,
            "stamina": round(gs.stamina, 1),
        }
        d["energy_hint"] = "energy units (eat below 320)" if gs.energy < 350 else "energy ok"
        d["water_hint"] = "water units (drink below 320)" if gs.water < 350 else "water ok"
        if extra:
            d.update(extra)
        return d

    def _mission_context(self) -> dict[str, str]:
        path = self.goal_file
        if not path:
            return {}
        try:
            f = Path(path)
            if not f.exists():
                return {}
            raw = f.read_text(encoding="utf-8").strip()
            if not raw:
                return {}
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                return {"goal": raw[:400], "prompt": ""}
            if isinstance(data, dict):
                return {
                    "goal": str(data.get("goal", ""))[:400],
                    "prompt": str(data.get("prompt", ""))[:700],
                }
        except OSError:
            pass
        return {}

    def _decisions_log_path(self) -> Path | None:
        configured = str(getattr(self.settings, "decision_log_file", "") or "")
        if configured:
            return Path(configured)
        # Default is the live profile dir; never write there from tests.
        import sys

        if "pytest" in sys.modules:
            return None
        return Path(self.goal_file).parent / "decisions.jsonl"

    def _log_decision(
        self,
        gs: GameState,
        action: str,
        params: dict[str, Any],
        vision_used: bool,
        progress: dict[str, Any],
    ) -> None:
        try:
            rec: dict[str, Any] = {
                "ts": round(time.time(), 3),
                "source": "live_planner",
                "action": action,
                "params": params,
                "pos": [round(float(v), 1) for v in gs.position],
                "health": round(float(gs.health), 1),
                "goal_progress": progress,
                "vision": self.last_vision_info if vision_used else None,
            }
            p = self._decisions_log_path()
            if p is None:
                return
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception as exc:
            log.debug("planner decision log write failed: %s", exc)

    def decide(
        self,
        gs: GameState,
        extra: dict[str, Any] | None = None,
        lessons: list[str] | None = None,
    ) -> dict[str, Any]:
        self._tick += 1
        progress = self.progress.update(gs)
        user_obj: dict[str, Any] = {
            "state": self.state_summary(gs, extra),
            "lessons": (lessons or [])[-3:],
        }
        mission = self._mission_context()
        if mission:
            mission["progress"] = progress
            user_obj["mission"] = mission

        image_b64 = ""
        self.last_vision_info = None
        vision_used = False
        if self._vision_enabled() and self._tick % self.vision_every_n_ticks == 0:
            try:
                image_b64 = self.capture_frame()
                if image_b64:
                    vision_used = True
                    self.last_vision_info = {
                        "tick": self._tick,
                        "model": self.vision_model,
                        "bytes_b64": len(image_b64),
                        "head": image_b64[:48],
                    }
            except Exception as exc:
                log.warning("vision capture failed: %s", exc)

        result: dict[str, Any] = {"action": "move", "params": {"forward": 0.8, "duration": 4.0}}
        for _ in range(2):
            try:
                text = self._call(
                    self.decide_prompt,
                    json.dumps(user_obj, ensure_ascii=False),
                    260,
                    image_b64=image_b64,
                )
                m = re.search(r"\{.*\}", text, flags=re.S)
                if not m:
                    continue
                data = json.loads(m.group(0))
                act = str(data.get("action", "")).lower()
                if act not in ALLOWED_LLM_ACTIONS:
                    continue
                params = data.get("params") or {}
                if not isinstance(params, dict):
                    params = {}
                result = {"action": act, "params": params}
                break
            except Exception as exc:
                log.warning("planner call failed: %s", exc)
        self.progress.note_action(str(result.get("action", "")))
        self._log_decision(
            gs,
            str(result.get("action", "")),
            result.get("params") or {},
            vision_used,
            self.progress.to_dict(),
        )
        return result

    def reply_speech(
        self,
        heard: str | None,
        gs: GameState | None = None,
        context_note: str = "",
    ) -> str:
        sit = ""
        if gs is not None:
            sit = (
                f"Your health is {gs.health:.0f}, holding {gs.hands_item or 'nothing'}, "
                f"inventory sample: {', '.join(gs.inventory[:8])}."
            )
        if heard:
            prompt = f"{sit}\nA nearby player just said to you: {heard!r}\n{context_note}".strip()
        else:
            prompt = f"{sit}\nSituation: {context_note}".strip()
        try:
            text = self._call(self.voice_prompt, prompt, 120)
        except Exception as exc:
            log.warning("speech LLM failed: %s", exc)
            text = (
                "Hey, friendly here. Just scavenging for supplies, good luck out there."
                if self.persona == "Frost"
                else "Hey there, friendly survivor. Just looking for supplies."
            )
        text = (
            text.replace('"', "").replace("*", "").replace("\u2014", ", ").replace("&mdash;", ", ")
        )
        text = " ".join(text.split()).strip()
        if len(text) > 240:
            cut = text[:240]
            dot = cut.rfind(". ")
            text = cut[: dot + 1] if dot > 40 else cut.rstrip(",; ") + "."
        return text or "Friendly here, just scavenging."
