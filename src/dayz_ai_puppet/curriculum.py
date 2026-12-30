"""Curriculum goal engine: tracks progress counters, auto-advances stages, and stops cleanly."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

VALID_KINDS = {"equip_weapon", "kill_zombies", "reach_point", "vitals_min", "survive_time"}
WEAPON_HINTS = ("knife", "axe", "machete", "crowbar", "wrench", "bat", "shovel", "pipe", "stick")
SPAWN_COOLDOWN_S = 20.0


@dataclass(frozen=True)
class CurriculumStage:
    id: str
    kind: str
    goal: str
    prompt: str = ""
    target_count: int = 1
    x: float = 0.0
    z: float = 0.0
    radius: float = 15.0
    min_water: float = 0.0
    min_energy: float = 0.0
    duration_s: float = 30.0
    spawn_zombie: bool = False
    item_types: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("stage id must be non-empty")
        if self.kind not in VALID_KINDS:
            raise ValueError(f"unknown curriculum stage kind {self.kind!r}")
        if self.kind == "kill_zombies" and self.target_count < 1:
            raise ValueError("kill_zombies target_count must be >= 1")
        if self.kind == "reach_point" and self.radius <= 0:
            raise ValueError("reach_point radius must be > 0")
        if self.kind == "survive_time" and self.duration_s <= 0:
            raise ValueError("survive_time duration_s must be > 0")
        if self.kind == "vitals_min" and self.min_water <= 0 and self.min_energy <= 0:
            raise ValueError("vitals_min requires min_water or min_energy > 0")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CurriculumStage:
        known = {
            "id",
            "kind",
            "goal",
            "prompt",
            "target_count",
            "x",
            "z",
            "radius",
            "min_water",
            "min_energy",
            "duration_s",
            "spawn_zombie",
            "item_types",
        }
        kwargs = {k: v for k, v in data.items() if k in known}
        if "item_types" in kwargs:
            kwargs["item_types"] = tuple(str(t) for t in kwargs["item_types"])
        return cls(**kwargs)


@dataclass
class CurriculumTick:
    goal: str
    prompt: str
    stage_label: str
    progress_text: str
    command: dict[str, Any] | None = None
    skip_llm: bool = False
    completed_stage: CurriculumStage | None = None
    completion_summary: str = ""
    completed_all: bool = False


def default_stages() -> list[CurriculumStage]:
    return [
        CurriculumStage(
            id="kill_training_infected",
            kind="kill_zombies",
            goal="Defeat and kill 1 training infected using melee attack.",
            prompt=(
                "A training zombie is spawned ahead for you. Keep stance stand and attack it; "
                "the combat coach also pursues tracked zombies. Watch progress and zombies_killed."
            ),
            target_count=1,
            spawn_zombie=True,
        )
    ]


def load_curriculum_stages(path: str = "") -> list[CurriculumStage]:
    if not path:
        return default_stages()
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    entries = raw.get("stages") if isinstance(raw, dict) else raw
    if not isinstance(entries, list) or not entries:
        raise ValueError("curriculum file must contain a non-empty list of stages")
    return [CurriculumStage.from_dict(d) for d in entries]


def point_distance(gs: Any, x: float, z: float) -> float:
    return math.hypot(float(gs.position[0]) - x, float(gs.position[2]) - z)


class CurriculumEngine:
    def __init__(
        self,
        stages: list[CurriculumStage],
        now_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        if not stages:
            raise ValueError("curriculum needs at least one stage")
        self.stages = list(stages)
        self._now = now_fn
        self.index = 0
        self.completed = False
        self.history: list[dict[str, Any]] = []
        self._entered = False
        self._stage_start_kills = 0
        self._stage_start_time = 0.0
        self._last_spawn_time = -1e9
        self._blocked_streak = 0
        self._sidestep_sign = 1.0

    @property
    def current_stage(self) -> CurriculumStage | None:
        if self.completed or self.index >= len(self.stages):
            return None
        return self.stages[self.index]

    def _enter_stage(self, gs: Any, now: float) -> None:
        self._entered = True
        self._stage_start_kills = int(gs.zombies_killed)
        self._stage_start_time = now
        self._blocked_streak = 0

    def _stage_complete(self, stage: CurriculumStage, gs: Any, now: float) -> tuple[bool, str]:
        if stage.kind == "equip_weapon":
            hands = (gs.hands_item or "").lower()
            if stage.item_types:
                targets = tuple(t.lower() for t in stage.item_types)
                ok = any(hands == t or hands.startswith(t) for t in targets if hands)
            else:
                ok = bool(hands) and any(h in hands for h in WEAPON_HINTS)
            return ok, f"holding {gs.hands_item or 'empty'}"
        if stage.kind == "kill_zombies":
            killed = int(gs.zombies_killed) - self._stage_start_kills
            return killed >= stage.target_count, f"killed {killed}/{stage.target_count} zombies"
        if stage.kind == "reach_point":
            dist = point_distance(gs, stage.x, stage.z)
            return dist <= stage.radius, f"reached within {dist:.1f}m (radius {stage.radius:.0f}m)"
        if stage.kind == "vitals_min":
            w_ok = stage.min_water <= 0 or float(gs.water) >= stage.min_water
            e_ok = stage.min_energy <= 0 or float(gs.energy) >= stage.min_energy
            return (w_ok and e_ok), f"water={gs.water:.0f}, energy={gs.energy:.0f}"
        elapsed = now - self._stage_start_time
        return elapsed >= stage.duration_s, f"survived {elapsed:.1f}s of {stage.duration_s:.0f}s"

    def _progress_text(self, stage: CurriculumStage, gs: Any, now: float) -> str:
        if stage.kind == "kill_zombies":
            killed = int(gs.zombies_killed) - self._stage_start_kills
            return (
                f"{killed}/{stage.target_count} kills this stage "
                f"(total zombies_killed={gs.zombies_killed})"
            )
        if stage.kind == "reach_point":
            dist = point_distance(gs, stage.x, stage.z)
            return (
                f"{dist:.1f}m from checkpoint ({stage.x:.0f}, {stage.z:.0f}), "
                f"need <={stage.radius:.0f}m"
            )
        if stage.kind == "equip_weapon":
            return f"hands={gs.hands_item or 'empty'}"
        if stage.kind == "vitals_min":
            return (
                f"water={gs.water:.0f} (min {stage.min_water:.0f}), "
                f"energy={gs.energy:.0f} (min {stage.min_energy:.0f})"
            )
        elapsed = now - self._stage_start_time
        return f"{elapsed:.0f}/{stage.duration_s:.0f}s elapsed"

    def evaluate(self, gs: Any, moved_m: float = 0.0) -> CurriculumTick:
        now = self._now()
        if self.completed:
            return CurriculumTick(
                goal="Curriculum complete", prompt="", stage_label="completed",
                progress_text="complete", completed_all=True,
            )

        completed_stage: CurriculumStage | None = None
        completion_summary = ""

        for _ in range(len(self.stages)):
            stage = self.stages[self.index]
            if not self._entered:
                self._enter_stage(gs, now)
            done, detail = self._stage_complete(stage, gs, now)
            if not done:
                break
            self.history.append({
                "id": stage.id, "completed_at": round(now, 3), "detail": detail,
            })
            completed_stage = stage
            completion_summary = detail
            self.index += 1
            self._entered = False
            if self.index >= len(self.stages):
                self.completed = True
                return CurriculumTick(
                    goal="Curriculum complete", prompt="", stage_label="completed",
                    progress_text="complete", completed_stage=completed_stage,
                    completion_summary=completion_summary, completed_all=True,
                )

        stage = self.stages[self.index]
        progress = self._progress_text(stage, gs, now)
        prompt = stage.prompt
        hint = (
            f"Auto-tracked stage progress: {progress}. "
            "Stages advance automatically on completion."
        )
        prompt = f"{prompt} {hint}".strip()

        base = {
            "goal": stage.goal,
            "prompt": prompt,
            "stage_label": f"{stage.id} ({self.index + 1}/{len(self.stages)})",
            "progress_text": progress,
            "completed_stage": completed_stage,
            "completion_summary": completion_summary,
        }

        need_spawn = (
            stage.kind == "kill_zombies"
            and stage.spawn_zombie
            and int(gs.tracked_zombies_alive) == 0
            and (int(gs.zombies_killed) - self._stage_start_kills) < stage.target_count
        )
        if need_spawn and now - self._last_spawn_time >= SPAWN_COOLDOWN_S:
            self._last_spawn_time = now
            return CurriculumTick(
                **base,
                command={"action": "spawn_zombie", "param": ""},
                skip_llm=True,
            )

        if "blocked" in (gs.last_action_result or "").lower() and moved_m < 1.5:
            self._blocked_streak += 1
        else:
            self._blocked_streak = max(0, self._blocked_streak - 1)

        if self._blocked_streak >= 3:
            self._blocked_streak = 0
            sign = self._sidestep_sign
            self._sidestep_sign *= -1.0
            heading = math.degrees(math.atan2(gs.direction[0], gs.direction[2])) % 360.0
            sidestep = (heading + 90.0 * sign) % 360.0
            return CurriculumTick(
                **base,
                command={
                    "action": "move",
                    "distance": 8.0,
                    "right": 0.0,
                    "yaw_delta": 0.0,
                    "param": "",
                    "heading_bearing": round(sidestep, 1),
                },
                skip_llm=True,
            )

        return CurriculumTick(**base)
