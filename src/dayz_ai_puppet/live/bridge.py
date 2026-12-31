"""Clean single-writer client for the server-side JSON command and state bridge."""

from __future__ import annotations

import json
import math
import os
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
    "drone",
}


class ServerBridge:
    def __init__(
        self,
        command_file: str,
        state_file: str,
        max_state_age_s: float = 20.0,
        state_client: ServerStateClient | None = None,
        drone_cmd_file: str = "",
        drone_owner: str = "",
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
        self.drone_cmd_path = Path(
            drone_cmd_file
            or os.environ.get(
                "DAYZ_DRONE_CMD_FILE", "/var/home/a/dayz-server/profiles/DayZDrone/drone_cmd.json"
            )
        )
        self.drone_state_path = self.drone_cmd_path.with_name("drone_state.json")
        self.drone_owner = drone_owner or os.environ.get("DAYZ_DRONE_AI_TAG", "ai:Frost")
        self._drone_seq = 0
        if self.drone_cmd_path.exists():
            try:
                self._drone_seq = int(json.loads(self.drone_cmd_path.read_text()).get("seq", 0))
            except Exception:
                self._drone_seq = 0
        if self._drone_seq >= 2_000_000_000:
            self._drone_seq = 0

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
        if action == "drone":
            return self.apply_drone(p)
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

    def drone_state_snapshot(self) -> dict[str, Any]:
        try:
            if self.drone_state_path.exists():
                data = json.loads(self.drone_state_path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError):
            pass
        return {}

    def _write_drone_cmd(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._drone_seq = (self._drone_seq % 2_000_000_000) + 1
            payload["seq"] = self._drone_seq
            self.drone_cmd_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.drone_cmd_path.with_name(
                self.drone_cmd_path.name + f".{os.getpid()}.{self._drone_seq}.tmp"
            )
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            tmp.replace(self.drone_cmd_path)
            return {"drone_cmd": True, **payload}

    def apply_drone(self, p: dict[str, Any]) -> dict[str, Any]:
        op = str(p.get("op") or p.get("kind") or "").lower()
        owner = str(p.get("owner") or self.drone_owner)
        drone_id = str(p.get("drone_id") or "")
        cx = float(p.get("_x", p.get("origin_x", 0.0)) or 0.0)
        cz = float(p.get("_z", p.get("origin_z", 0.0)) or 0.0)
        dx = float(p.get("_dx", 1.0) or 1.0)
        dz = float(p.get("_dz", 0.0) or 0.0)
        norm = math.hypot(dx, dz) or 1.0
        dx, dz = dx / norm, dz / norm

        cmd: dict[str, Any] = {"owner": owner, "droneId": drone_id}
        if op == "spawn":
            cmd["action"] = "spawn_drone"
            cmd["param"] = str(p.get("tier", "recon"))
            if "x" in p and "z" in p and not p.get("_x"):
                cmd["x"] = float(p["x"])
                cmd["z"] = float(p["z"])
            else:
                ahead = float(p.get("distance", 8.0))
                cmd["x"] = round(cx + dx * ahead, 2)
                cmd["z"] = round(cz + dz * ahead, 2)
        elif op in ("claim", "adopt"):
            cmd["action"] = "claim_nearby"
            cmd["x"] = round(cx, 2)
            cmd["z"] = round(cz, 2)
            cmd["value"] = max(5.0, min(200.0, float(p.get("radius", 60.0))))
        elif op == "goto":
            cmd["action"] = "goto"
            if "heading_bearing" in p or "bearing" in p:
                bearing = float(p.get("heading_bearing", p.get("bearing", 0.0)))
                dist = max(
                    5.0,
                    min(800.0, float(p.get("distance", p.get("distance_m", 80.0)))),
                )
                rad = math.radians(bearing)
                tx = cx + math.sin(rad) * dist
                tz = cz + math.cos(rad) * dist
            else:
                tx = float(p.get("x", cx))
                tz = float(p.get("z", cz))
            cmd["x"] = round(tx, 2)
            cmd["z"] = round(tz, 2)
            cmd["y"] = float(p.get("y", 0.0))
        elif op == "move":
            cmd["action"] = "move"
            cmd["fwd"] = max(-1.0, min(1.0, float(p.get("fwd", p.get("forward", 1.0)))))
            cmd["strafe"] = max(-1.0, min(1.0, float(p.get("strafe", p.get("right", 0.0)))))
            cmd["climb"] = max(-1.0, min(1.0, float(p.get("climb", 0.0))))
            cmd["yawRate"] = max(-1.0, min(1.0, float(p.get("yaw_rate", p.get("yawRate", 0.0)))))
            cmd["value"] = max(0.5, min(12.0, float(p.get("duration", 4.0))))
        elif op in ("camera", "cam"):
            mode = str(p.get("mode", p.get("camera", "day"))).lower()
            if mode == "nv":
                mode = "night"
            elif mode in ("flir", "heat"):
                mode = "thermal"
            if mode not in ("day", "night", "thermal"):
                mode = "day"
            cmd["action"] = "set_camera"
            cmd["param"] = mode
        elif op in ("mortar", "drop_mortar"):
            cmd["action"] = "drop_mortar"
        elif op in ("payload", "drop_payload"):
            cmd["action"] = "drop_payload"
            cmd["param"] = str(p.get("item", p.get("param", "Pear")))[:40]
        elif op in ("load", "load_payload"):
            cmd["action"] = "load_payload"
            cmd["param"] = str(p.get("item", p.get("param", "mortars")))[:40]
        elif op in ("return", "return_home", "come_back"):
            cmd["action"] = "return_land"
            cmd["x"] = round(float(p.get("x", cx)), 2) if p.get("x") is not None else round(cx, 2)
            cmd["z"] = round(float(p.get("z", cz)), 2) if p.get("z") is not None else round(cz, 2)
        elif op in ("takeoff", "hover", "follow", "land", "despawn"):
            cmd["action"] = op
        elif op in ("rtl", "return"):
            cmd["action"] = "rtl"
        else:
            cmd["action"] = "hover"
        return self._write_drone_cmd(cmd)

    def apply_dict(self, d: dict[str, Any]) -> dict[str, Any]:
        return self.apply(str(d.get("action", "stop")), d.get("params") or {})
