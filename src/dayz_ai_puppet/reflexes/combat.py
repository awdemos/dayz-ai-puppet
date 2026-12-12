"""Hardcoded reflex layer for sub-second reactions bypassing the LLM."""

from __future__ import annotations

import logging
from typing import Any

from dayz_ai_puppet.agent.actions import Action, ActionType
from dayz_ai_puppet.config import Settings

log = logging.getLogger(__name__)


class ReflexCondition:
    def __init__(
        self,
        name: str,
        check_fn,
        action: ActionType,
        priority: int = 0,
        debounce: bool = False,
    ) -> None:
        self.name = name
        self.check_fn = check_fn
        self.action = action
        self.priority = priority
        # When True, the reflex fires only on the false->true transition of
        # its condition, so a persistent state (e.g. bleeding) cannot latch
        # the agent into the reflex action forever.
        self.debounce = debounce


class CombatReflexes:
    def __init__(self, settings: Settings) -> None:
        self.melee_range = settings.reflex_melee_range
        self.low_health_threshold = settings.reflex_low_health_threshold
        self._conditions = [
            ReflexCondition(
                "under_attack", self._check_under_attack,
                ActionType.PRONE, priority=10, debounce=True,
            ),
            ReflexCondition("melee_range", self._check_melee_range, ActionType.SHOOT, priority=8),
            ReflexCondition("low_health", self._check_low_health, ActionType.HEAL, priority=6),
        ]
        self._debounce_state: dict[str, bool] = {}

    def check(self, game_state: dict[str, Any]) -> Action | None:
        for condition in sorted(self._conditions, key=lambda c: -c.priority):
            triggered = condition.check_fn(game_state)
            if condition.debounce:
                if not triggered:
                    self._debounce_state[condition.name] = False
                    continue
                if self._debounce_state.get(condition.name):
                    # Already fired for this episode; stay quiet.
                    continue
                self._debounce_state[condition.name] = True
                log.info("reflex triggered: %s → %s", condition.name, condition.action.value)
                return Action(
                    type=condition.action,
                    thought=f"reflex:{condition.name}",
                )
            elif triggered:
                log.info("reflex triggered: %s → %s", condition.name, condition.action.value)
                return Action(
                    type=condition.action,
                    thought=f"reflex:{condition.name}",
                )
        return None

    def _check_under_attack(self, state: dict[str, Any]) -> bool:
        recent_damage = state.get("recent_damage", 0)
        is_bleeding = state.get("bleeding", False)
        return bool(recent_damage > 0 or is_bleeding)

    def _check_melee_range(self, state: dict[str, Any]) -> bool:
        nearby = state.get("nearby_entities", [])
        for entity in nearby:
            dist = entity.get("distance", float("inf"))
            etype = entity.get("type", "").lower()
            if dist <= self.melee_range and "infected" in etype:
                return True
        return False

    def _check_low_health(self, state: dict[str, Any]) -> bool:
        health = state.get("health", 100)
        max_health = state.get("max_health", 100)
        if not isinstance(max_health, (int, float)) or max_health <= 0:
            return False
        return bool((health / max_health) < self.low_health_threshold)
