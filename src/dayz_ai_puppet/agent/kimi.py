"""Kimi 2.6 Vision API client using the OpenAI SDK."""

from __future__ import annotations

import json
import logging
import re
import time
from collections import deque
from pathlib import Path
from typing import Any

from openai import OpenAI
from openai.types.chat import (
    ChatCompletionAssistantMessageParam,
    ChatCompletionContentPartImageParam,
    ChatCompletionContentPartTextParam,
    ChatCompletionSystemMessageParam,
    ChatCompletionUserMessageParam,
)

from dayz_ai_puppet.agent.actions import Action, ActionType, parse_actions
from dayz_ai_puppet.agent.prompts import (
    TEXT_PLANNER_SYSTEM_PROMPT,
    build_system_prompt,
    format_game_state,
)
from dayz_ai_puppet.config import Settings

log = logging.getLogger(__name__)

MessageParam = (
    ChatCompletionSystemMessageParam
    | ChatCompletionUserMessageParam
    | ChatCompletionAssistantMessageParam
)


class DayZAgent:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.client = OpenAI(
            api_key=settings.kimi_api_key or "none",
            base_url=settings.kimi_base_url,
        )
        self.model = settings.kimi_model
        self.text_client: OpenAI | None = None
        if settings.planner_base_url:
            self.text_client = OpenAI(
                api_key=settings.planner_api_key or "none",
                base_url=settings.planner_base_url,
                timeout=30.0,
            )
        self.short_term_memory: deque[dict[str, Any]] = deque(
            maxlen=settings.max_short_term_memory,
        )

    def has_planner(self) -> bool:
        return self.text_client is not None

    def decide(
        self,
        screenshot_b64: str,
        game_state: dict[str, Any] | None = None,
        lessons: list[str] | None = None,
    ) -> list[Action]:
        if self.text_client is not None and not screenshot_b64:
            return self._decide_text_planner(game_state, lessons)

        messages = self._build_messages(screenshot_b64, game_state, lessons)

        self._refresh_token()
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": self.settings.kimi_max_tokens,
        }
        if self.settings.kimi_temperature is not None:
            kwargs["temperature"] = self.settings.kimi_temperature

        for attempt in range(3):
            try:
                response = self.client.chat.completions.create(**kwargs)
                text = response.choices[0].message.content or ""
                actions = self._parse_response(text)
                self.short_term_memory.append({"role": "assistant", "content": text})
                return actions
            except Exception as exc:
                log.warning("API call attempt %d failed: %s", attempt + 1, exc)
                if getattr(exc, "status_code", None) == 401:
                    self._refresh_token()
                if attempt < 2:
                    time.sleep(2 ** attempt)

        log.error("all API attempts failed, returning STOP")
        return [Action(type=ActionType.STOP)]

    def _decide_text_planner(
        self,
        game_state: dict[str, Any] | None = None,
        lessons: list[str] | None = None,
    ) -> list[Action]:
        assert self.text_client is not None
        system_prompt = TEXT_PLANNER_SYSTEM_PROMPT
        if lessons:
            joined = "\n".join(f"- {lesson}" for lesson in lessons[:3])
            system_prompt += "\nRecent lessons:\n" + joined

        state_text = "No game state available."
        if game_state:
            goal = game_state.get("agent_goal", "")
            extra = game_state.get("agent_prompt", "")
            if goal:
                state_text += f"Goal: {goal}\n"
            if extra:
                state_text += f"Custom instructions: {extra}\n"
            state_text += format_game_state(
                health=game_state.get("health", 100),
                blood=game_state.get("blood", 5000),
                energy=game_state.get("energy", 100),
                water=game_state.get("water", 100),
                position=tuple(game_state.get("position", (0, 0, 0))),
                direction=tuple(game_state.get("direction", (1, 0, 0))),
                inventory=game_state.get("inventory", []),
                hands_item=game_state.get("hands_item", ""),
                nearby_entities=game_state.get("nearby_entities", []),
                time_of_day=game_state.get("time_of_day", ""),
                temperature=game_state.get("temperature", 36.0),
                nearby_items=game_state.get("nearby_items", []),
            )
            state_text += (
                f"\nStance: {game_state.get('stance', 'stand')} | "
                f"Last action result: {game_state.get('last_action_result', 'none')}\n"
                f"Telemetry: ground_height={game_state.get('ground_height', 0):.2f}m, "
                f"terrain_ahead_20={game_state.get('terrain_ahead_20', 50):.2f}m, "
                f"water_ahead={game_state.get('water_ahead', False)}, "
                f"moved_since_last={game_state.get('moved_since_last_m', 0):.2f}m"
            )
            if game_state.get("nav_target_name"):
                state_text += (
                    f", nav_target={game_state['nav_target_name']}, "
                    f"nav_bearing={game_state.get('nav_bearing_deg', 0):.0f} deg, "
                    f"nav_distance={game_state.get('nav_distance_m', 0):.0f}m, "
                    f"heading_error={game_state.get('heading_error_deg', 0):.1f} deg"
                )

        if game_state and game_state.get("curriculum_stage"):
            state_text += (
                f"\nCurriculum: {game_state['curriculum_stage']}, "
                f"progress={game_state.get('curriculum_progress', '')}"
            )
            if "curriculum_target_bearing_deg" in game_state:
                state_text += (
                    f", checkpoint_bearing={game_state['curriculum_target_bearing_deg']:.0f} deg"
                )
            state_text += " (advances automatically on completion; do not repeat finished stages)"

        if game_state and game_state.get("nearby_landmarks_text"):
            state_text += f"\nNearby towns/landmarks: {game_state['nearby_landmarks_text']}"
        recent_lines = []
        for m in list(self.short_term_memory)[-3:]:
            recent_lines.append(f"- {m['content'][:240]}")
        if recent_lines:
            state_text += "\nRecent decisions:\n" + "\n".join(recent_lines)
        state_text += "\nDecide the next action toward your goal now. JSON only."

        messages: list[MessageParam] = [
            ChatCompletionSystemMessageParam(role="system", content=system_prompt),
            ChatCompletionUserMessageParam(role="user", content=state_text),
        ]

        for attempt in range(3):
            try:
                response = self.text_client.chat.completions.create(
                    model=self.settings.planner_model,
                    messages=messages,
                    max_tokens=self.settings.planner_max_tokens,
                    temperature=0.2,
                    extra_body={"chat_template_kwargs": {"enable_thinking": False}},
                )
                text = response.choices[0].message.content or ""
                actions = self._parse_response(text)
                self.short_term_memory.append({"role": "assistant", "content": text})
                return actions
            except Exception as exc:
                log.warning("Planner API attempt %d failed: %s", attempt + 1, exc)
                if attempt < 2:
                    time.sleep(1)

        log.error("all planner API attempts failed, returning STOP")
        return [Action(type=ActionType.STOP)]

    def _refresh_token(self) -> None:
        path = self.settings.kimi_token_file
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            token = data.get("access_token") or ""
            if token:
                self.client.api_key = token
        except Exception as exc:
            log.debug("token file refresh skipped: %s", exc)

    def _build_messages(
        self,
        screenshot_b64: str,
        game_state: dict[str, Any] | None,
        lessons: list[str] | None,
    ) -> list[MessageParam]:
        location = ""
        vitals = None
        if game_state:
            pos = game_state.get("position")
            if pos:
                location = f"({pos[0]:.0f}, {pos[1]:.0f}, {pos[2]:.0f})"
            vitals = {
                "health": game_state.get("health", 100),
                "blood": game_state.get("blood", 5000),
                "energy": game_state.get("energy", 100),
                "water": game_state.get("water", 100),
            }

        system_prompt = build_system_prompt(
            lessons=lessons, location=location, vitals=vitals,
        )

        messages: list[MessageParam] = [
            ChatCompletionSystemMessageParam(role="system", content=system_prompt),
        ]

        for memory in self.short_term_memory:
            messages.append(
                ChatCompletionAssistantMessageParam(
                    role="assistant", content=memory["content"],
                ),
            )

        state_text = ""
        if game_state:
            state_text = format_game_state(
                health=game_state.get("health", 100),
                blood=game_state.get("blood", 5000),
                energy=game_state.get("energy", 100),
                water=game_state.get("water", 100),
                position=tuple(game_state.get("position", (0, 0, 0))),
                direction=tuple(game_state.get("direction", (1, 0, 0))),
                inventory=game_state.get("inventory", []),
                hands_item=game_state.get("hands_item", ""),
                nearby_entities=game_state.get("nearby_entities", []),
                time_of_day=game_state.get("time_of_day", ""),
                temperature=game_state.get("temperature", 36.0),
            )

        user_content: list[
            ChatCompletionContentPartTextParam | ChatCompletionContentPartImageParam
        ] = []
        if state_text:
            user_content.append(
                ChatCompletionContentPartTextParam(type="text", text=state_text),
            )
        user_content.append(
            ChatCompletionContentPartImageParam(
                type="image_url",
                image_url={"url": screenshot_b64},
            ),
        )

        messages.append(
            ChatCompletionUserMessageParam(role="user", content=user_content),
        )
        return messages

    def _parse_response(self, text: str) -> list[Action]:
        json_text = self._extract_json(text)
        if json_text is None:
            log.warning("no JSON found in response: %s", text[:200])
            return [Action(type=ActionType.STOP)]

        try:
            data = json.loads(json_text)
            return parse_actions(data)
        except json.JSONDecodeError as exc:
            log.warning("JSON parse error: %s — text: %s", exc, text[:200])
            return [Action(type=ActionType.STOP)]

    @staticmethod
    def _extract_json(text: str) -> str | None:
        """Extract the first balanced JSON object from a response.

        A greedy regex like ``\\{[\\s\\S]*\\}`` grabs from the first ``{``
        to the last ``}``, so trailing prose containing ``}`` corrupts the
        payload. Prefer a fenced block, then scan for the first balanced
        object (string- and escape-aware).
        """
        fenced = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", text, flags=re.DOTALL)
        if fenced:
            return fenced.group(1)
        starts = [p for p in (text.find("{"), text.find("[")) if p >= 0]
        if not starts:
            return None
        start = min(starts)
        open_ch = text[start]
        close_ch = "}" if open_ch == "{" else "]"
        depth = 0
        in_string = False
        escaped = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    return text[start : i + 1]
        return None
