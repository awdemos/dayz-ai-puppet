"""Clean single-writer client for the server-side JSON command and state bridge."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from dayz_ai_puppet.server.state_client import GameState, ServerStateClient

ALLOWED_BRIDGE_ACTIONS = {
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
    "spawn_zombie",
}


class ServerBridge:
    def __init__(
        self,
        command_file: str,
        state_file: str,
        max_state_age_s: float = 20.0,
        state_client: ServerStateClient | None = None,
    ) -> None:
        self.command_path = Path(command_file)
        self._lock = threading.Lock()
        self._seq = 0
        if self.command_path.exists():
            try:
                self._seq = int(json.loads(self.command_path.read_text()).get("seq", 0))
            except Exception:
                self._seq = 0
        if self._seq >= 2_000_000_000:
            self._seq = 0
        self.state_client = state_client or ServerStateClient(
            url="", fallback_file=state_file, timeout=3.0, max_age_s=max_state_age_s
        )
        self.command_count = 0

    def get_state(self) -> GameState:
        return self.state_client.get_state()

    def close(self) -> None:
        self.state_client.close()

    def send(
        self,
        action: str,
        distance: float = 0.0,
        right: float = 0.0,
        yaw_delta: float = 0.0,
        param: str = "",
        heading_bearing: float = -1.0,
    ) -> dict[str, Any]:
        with self._lock:
            self._seq = (self._seq % 2_000_000_000) + 1
            payload = {
                "seq": self._seq,
                "action": action,
                "distance": round(max(-200.0, min(200.0, float(distance))), 3),
                "right": round(max(-200.0, min(200.0, float(right))), 3),
                "yaw_delta": round(max(-360.0, min(360.0, float(yaw_delta))), 3),
                "param": str(param)[:80],
                "heading_bearing": round(float(heading_bearing), 3),
            }
            tmp = self.command_path.with_suffix(
                self.command_path.suffix + f".{threading.get_ident()}.tmp"
            )
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            tmp.replace(self.command_path)
            self.command_count += 1
            return payload

    def apply(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        p = params or {}
        if action not in ALLOWED_BRIDGE_ACTIONS:
            return self.send("stop")
        if action == "move":
            duration = max(0.5, min(8.0, float(p.get("duration", 3.0))))
            speed = 5.0
            fwd = max(-1.0, min(1.0, float(p.get("forward", 1.0))))
            rgt = max(-1.0, min(1.0, float(p.get("right", 0.0))))
            hb = float(p.get("heading_bearing", -1.0))
            return self.send("move", fwd * duration * speed, rgt * duration * speed, 0.0, "", hb)
        if action == "look":
            yaw = max(-180.0, min(180.0, float(p.get("yaw", p.get("yaw_delta", 0.0)))))
            return self.send("move", 0.0, 0.0, yaw, "", -1.0)
        if action == "stance":
            s = str(p.get("stance", "stand")).lower()
            if s not in ("stand", "crouch", "prone"):
                s = "stand"
            return self.send("stance", param=s)
        if action in ("equip", "loot", "drop"):
            return self.send(action, param=str(p.get("item", ""))[:60])
        if action == "spawn_zombie":
            return self.send("spawn_zombie", param=str(p.get("item", p.get("param", ""))))
        return self.send(action)

    def apply_dict(self, d: dict[str, Any]) -> dict[str, Any]:
        return self.apply(str(d.get("action", "stop")), d.get("params") or {})
