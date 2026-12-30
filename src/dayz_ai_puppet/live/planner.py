"""Clean Mac Studio text planner for strategic actions and spoken voice replies."""

from __future__ import annotations

import json
import logging
import re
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


class LivePlanner:
    def __init__(
        self, settings: Any, persona: str = "Frost", persona_style: str = ""
    ) -> None:
        self.settings = settings
        self.persona = persona
        self.persona_style = persona_style
        self.client = OpenAI(
            api_key=settings.planner_api_key or "none",
            base_url=settings.planner_base_url,
            timeout=75.0,
            max_retries=0,
        )
        self.model = settings.planner_model
        self.decide_prompt = PLANNER_PROMPT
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

    def _call(self, system: str, user: str, max_tokens: int) -> str:
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0.2,
            max_tokens=max_tokens,
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        )
        return (resp.choices[0].message.content or "").strip()

    def state_summary(self, gs: GameState, extra: dict[str, Any] | None = None) -> dict[str, Any]:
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
            "nearby_entities": (
                getattr(gs, "nearby_targets", None) or gs.nearby_entities or []
            )[:8],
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

    def decide(
        self,
        gs: GameState,
        extra: dict[str, Any] | None = None,
        lessons: list[str] | None = None,
    ) -> dict[str, Any]:
        user_obj = {"state": self.state_summary(gs, extra), "lessons": (lessons or [])[-3:]}
        for _ in range(2):
            try:
                text = self._call(self.decide_prompt, json.dumps(user_obj, ensure_ascii=False), 260)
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
                return {"action": act, "params": params}
            except Exception as exc:
                log.warning("planner call failed: %s", exc)
        return {"action": "move", "params": {"forward": 0.8, "duration": 4.0}}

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
