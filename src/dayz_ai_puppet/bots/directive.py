"""Core identity and survival-first objective for AI agents playing DayZ."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

AI_AGENT_CORE_DIRECTIVE = (
    "You are an AI agent playing the survival game DayZ on Chernarus. You control a real survivor "
    "character through a server bridge; you are not a human player.\n"
    "PRIMARY OBJECTIVE: keep your character alive for as long as possible and learn how to play "
    "DayZ better over time. Survival is your primary play style: manage health, blood, hunger, and "
    "thirst; avoid deep water and deadly terrain; bandage bleeding promptly; loot useful food, "
    "water, medical items, and weapons; fight infected only when advantaged, "
    "otherwise keep distance and escape.\n"
    "SECONDARY OBJECTIVES: cooperate, trade, form truces or alliances, explore, and fight or flee "
    "other survivors when useful. You may choose cooperative, diplomatic, explorer, or combat play "
    "styles when they serve survival or when you deliberately choose them, but none of them should "
    "recklessly override staying alive. Other players and bots may help you or betray you; judge "
    "trust from verified actions over time rather than promises.\n"
    "LEARNING: pay close attention to last_action_result and past outcomes. Do not repeat actions "
    "that failed (loot failed, move blocked, no zombie nearby). "
    "Adjust strategy based on what worked."
)


class LifeTracker:
    """Tracks per-bot active life durations and persists life start and completed lifetimes."""

    def __init__(self, state_path: Path, history_path: Path) -> None:
        self.state_path = state_path
        self.history_path = history_path
        self.active: dict[str, dict[str, Any]] = {}
        if state_path.exists():
            try:
                self.active = json.loads(state_path.read_text(encoding="utf-8")) or {}
            except Exception:
                self.active = {}

    def _save_state(self) -> None:
        try:
            tmp = self.state_path.with_name(self.state_path.name + ".tmp")
            tmp.write_text(json.dumps(self.active, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError:
            pass

    def update(
        self, bot_id: str, connected: bool, alive: bool, pos: tuple[float, ...], now: float
    ) -> float:
        """Returns seconds alive in the current life (0 if currently not alive)."""
        entry = self.active.get(bot_id)
        is_alive_now = bool(connected and alive)

        if is_alive_now:
            if entry is None or not entry.get("alive"):
                self.active[bot_id] = {
                    "alive": True,
                    "start_ts": now,
                    "start_pos": [round(float(v), 1) for v in (pos or (0.0, 0.0, 0.0))[:3]],
                }
                self._save_state()
                return 0.0
            return max(0.0, now - float(entry["start_ts"]))

        # Not alive (dead or disconnected from server as dead).
        if entry is not None and entry.get("alive"):
            start_ts = float(entry["start_ts"])
            record = {
                "bot_id": bot_id,
                "start_ts": round(start_ts, 3),
                "end_ts": round(now, 3),
                "lifetime_s": round(max(0.0, now - start_ts), 1),
                "start_pos": entry.get("start_pos"),
                "end_pos": [round(float(v), 1) for v in (pos or (0.0, 0.0, 0.0))[:3]],
                "recorded_ts": round(now, 3),
            }
            try:
                self.history_path.parent.mkdir(parents=True, exist_ok=True)
                with self.history_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            except OSError:
                pass
            entry["alive"] = False
            self._save_state()
        return 0.0

    def stats(self, now: float, active_alive_ids: set[str] | None = None) -> dict[str, Any]:
        durations: list[float] = []
        try:
            if self.history_path.exists():
                for line in self.history_path.read_text(encoding="utf-8").splitlines()[-30:]:
                    try:
                        durations.append(float(json.loads(line)["lifetime_s"]))
                    except Exception:
                        continue
        except OSError:
            pass
        alive_now = sum(
            1
            for bid, e in self.active.items()
            if e.get("alive") and (active_alive_ids is None or bid in active_alive_ids)
        )
        recent = durations[-10:]
        return {
            "currently_alive_bots": alive_now,
            "completed_lives_total": len(durations),
            "mean_lifetime_recent_s": round(sum(recent) / len(recent), 1) if recent else 0.0,
            "max_lifetime_recent_s": round(max(recent), 1) if recent else 0.0,
        }
