"""Deterministic survival policy and waypoint director for continuous live play."""

from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from dayz_ai_puppet.navigation.gps import GPSNavigator, Landmark

COMPASS_BEARINGS = {
    "N": 0.0,
    "NE": 45.0,
    "E": 90.0,
    "SE": 135.0,
    "S": 180.0,
    "SW": 225.0,
    "W": 270.0,
    "NW": 315.0,
}

FOOD_CLASSES = {
    "Pear",
    "Apple",
    "Banana",
    "Orange",
    "Tomato",
    "Potato",
    "BellPepper",
    "BakedBeansCan",
    "PeachesCan",
    "SpaghettiCan",
    "Lunchmeat",
    "SardinesCan",
    "TunaCan",
    "CannedPork",
    "Crackers",
    "ChocolateBar",
    "Rice",
    "Achar",
    "Pajka",
    "CannedBakedBeans",
}
DRINK_CLASSES = {
    "SodaCan_Cola",
    "SodaCan_Pipsi",
    "SodaCan_Spite",
    "SodaCan_Kvass",
    "WaterBottle",
    "Canteen",
    "BottleVodka",
    "WaterBottleSmall",
}
MED_CLASSES = {
    "BandageDressing",
    "Bandage",
    "FirstAidKit",
    "EmergencyDressing",
    "Painkillers",
    "Rag",
}
FOOD_DRINK_CLASSES = FOOD_CLASSES | DRINK_CLASSES


@dataclass(frozen=True)
class GroundItem:
    name: str
    distance_m: float
    bearing_deg: float


def parse_ground_item(text: str) -> GroundItem | None:
    m = re.match(r"^(.+?)\s*\((\d+(?:\.\d+)?)m\s+([A-Z]{1,2})\)$", str(text).strip())
    if not m:
        return None
    b = COMPASS_BEARINGS.get(m.group(3))
    if b is None:
        return None
    return GroundItem(m.group(1).strip(), float(m.group(2)), b)


def parse_nearby_threats(gs: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for e in getattr(gs, "nearby_entities", None) or []:
        if isinstance(e, dict) and e.get("type") and "distance" in e:
            out.append(
                {
                    "type": str(e.get("type")),
                    "distance": float(e.get("distance", 999)),
                    "bearing": float(e.get("bearing", 0.0)),
                }
            )
    for s in getattr(gs, "nearby_targets", None) or []:
        m = re.match(
            r"^(Zombie|Player)(?::([^\s()]+))?\s*\((\d+(?:\.\d+)?)m\s+([A-Z]{1,2})\)$",
            str(s).strip(),
            re.I,
        )
        if m and m.group(4).upper() in COMPASS_BEARINGS:
            out.append(
                {
                    "type": m.group(1).capitalize(),
                    "distance": float(m.group(3)),
                    "bearing": COMPASS_BEARINGS[m.group(4).upper()],
                    "tag": m.group(2) or "",
                }
            )
    return out


def parse_ground_items(raw: list[str]) -> list[GroundItem]:
    out = []
    for s in raw or []:
        gi = parse_ground_item(s)
        if gi is not None:
            out.append(gi)
    return out


@dataclass
class PolicyDecision:
    action: dict[str, Any] | None = None
    ask_llm: bool = False
    reason: str = ""
    social_player: dict[str, Any] | None = None


class WaypointDirector:
    def __init__(
        self,
        navigator: GPSNavigator | None = None,
        rank_offset: int = 0,
        commit_min_s: float = 90.0,
    ) -> None:
        self.navigator = navigator or GPSNavigator()
        self._rank_offset = max(0, int(rank_offset))
        self._recent_names: deque[str] = deque(maxlen=10)
        self._current: Landmark | None = None
        # Hysteresis: once a target is committed, keep walking it for at least
        # commit_min_s (or until arrival / sustained blocking) instead of
        # re-deciding every tick and oscillating between waypoints.
        self.commit_min_s = commit_min_s
        self._commit_ts = 0.0
        self._blocked_ticks = 0

    def note_blocked(self, blocked: bool) -> None:
        self._blocked_ticks = self._blocked_ticks + 1 if blocked else 0

    def target_for(
        self, pos: tuple[float, float, float], now: float | None = None
    ) -> tuple[str, float, float, float, float]:
        if now is None:
            now = time.monotonic()
        if self._current is not None:
            d = self.navigator.distance(pos, (self._current.x, 0.0, self._current.z))
            arrived = d <= 70.0
            committed_long = now - self._commit_ts >= self.commit_min_s
            sustained_block = self._blocked_ticks >= 2
            if not (arrived or committed_long or sustained_block):
                b = self.navigator.bearing(pos, (self._current.x, 0.0, self._current.z))
                return (self._current.name, self._current.x, self._current.z, b, d)

        candidates = []
        for lm in self.navigator.landmarks:
            if lm.category not in ("city", "industrial", "coastal", "military", "medical"):
                continue
            d = self.navigator.distance(pos, (lm.x, 0.0, lm.z))
            if 120.0 <= d <= 3200.0 and lm.name not in self._recent_names:
                candidates.append((d, lm))
        candidates.sort(key=lambda t: t[0])
        pick = min(self._rank_offset, max(0, len(candidates) - 1)) if candidates else 0
        chosen = candidates[pick][1] if candidates else self._current
        if chosen is None:
            chosen = self.navigator.landmarks[0]
        self._current = chosen
        self._recent_names.append(chosen.name)
        self._commit_ts = now
        self._blocked_ticks = 0
        d = self.navigator.distance(pos, (chosen.x, 0.0, chosen.z))
        b = self.navigator.bearing(pos, (chosen.x, 0.0, chosen.z))
        return (chosen.name, chosen.x, chosen.z, b, d)


class SurvivalPolicy:
    """Priority arbiter. LLM consulted only on non-reflex strategic ticks."""

    JUNK_TOKENS = (
        "radiator",
        "tire",
        "wheel",
        "sparkplug",
        "glowstick",
        "chemlight",
        "car battery",
        "headlight",
        "mirror",
        "hose",
    )
    JUNK_CLASS_TOKENS = (
        "carbatter",
        "radiator",
        "sparkplug",
        "glowplug",
        "hose",
        "headlight",
        "brake",
        "piston",
        "motor",
        "tire",
        "wheel",
    )
    CLOTHES_TOKENS = (
        "tshirt",
        "shirt",
        "pants",
        "brieches",
        "jacket",
        "vest",
        "hoodie",
        "skirt",
        "coat",
        "jeans",
        "tracksuittop",
        "sweater",
    )
    PROTECTED_ITEM_TOKENS = (
        "knife",
        "axe",
        "machete",
        "crowbar",
        "wrench",
        "shovel",
        "ammo",
        "rifle",
        "pistol",
        "shotgun",
        "backpack",
        "bag",
        "hat",
        "mask",
        "gloves",
        "shoes",
        "boots",
    )

    def __init__(self, planner_min_interval_s: float = 7.0) -> None:
        self.planner_min_interval_s = planner_min_interval_s
        self._cooldowns: dict[str, float] = {}
        self._last_llm_time = 0.0
        self._speech_stop_sent = False
        self._anchor_pos: tuple[float, float] | None = None
        self._anchor_ts = 0.0
        self._blocked_hits = 0
        self._last_blocked_inc_ts = 0.0
        self._last_move_bearing = 0.0
        self._escape_until = 0.0
        self._escape_bearing = 0.0
        self._escape_offsets = [90.0, -90.0, 125.0, -125.0, 160.0, -160.0, 180.0]
        self._escape_idx = 0
        self._loot_fail_until: dict[str, float] = {}
        self._last_loot_item = ""
        self._inv_full_until = 0.0
        # Travel hysteresis (U-OSC): commit to a heading for travel_commit_min_s;
        # direction reversals need sustained counter-evidence (2+ consecutive
        # blocked ticks) or the commitment window expiring.
        self.travel_commit_min_s = 20.0
        self._travel_commit_ts = 0.0
        self._travel_bearing = 0.0
        self._counter_blocked = 0
        self._last_counter_block_ts = 0.0

    def _is_stuck(self, gs: Any, now: float) -> bool:
        pos = gs.position
        xy = (float(pos[0]), float(pos[2]))
        if self._anchor_pos is None:
            self._anchor_pos = xy
            self._anchor_ts = now
            return False
        moved = ((xy[0] - self._anchor_pos[0]) ** 2 + (xy[1] - self._anchor_pos[1]) ** 2) ** 0.5
        if moved >= 2.5:
            self._anchor_pos = xy
            self._anchor_ts = now
            self._blocked_hits = 0
            self._counter_blocked = 0
            return False
        result = str(getattr(gs, "last_action_result", "") or "").lower()
        if "blocked" in result or "partial" in result or "collid" in result:
            if now - self._last_blocked_inc_ts > 1.5:
                self._last_blocked_inc_ts = now
                self._blocked_hits += 1
                self._counter_blocked += 1
        else:
            self._blocked_hits = 0
            self._counter_blocked = 0
        stagnant_s = now - self._anchor_ts
        return self._blocked_hits >= 2 or stagnant_s > 8.0

    def _junk_drop_candidate(self, inv: set[str], hands: str) -> str:
        keep_lower = {c.lower() for c in FOOD_DRINK_CLASSES | MED_CLASSES}
        junk_hits: list[str] = []
        clothes_hits: list[str] = []
        for item in sorted(inv):
            ln = item.lower()
            if ln == hands or ln in keep_lower:
                continue
            if any(t in ln for t in self.PROTECTED_ITEM_TOKENS):
                continue
            if any(t in ln for t in self.JUNK_CLASS_TOKENS):
                junk_hits.append(item)
            elif any(t in ln for t in self.CLOTHES_TOKENS):
                clothes_hits.append(item)
        if junk_hits:
            return junk_hits[0]
        return clothes_hits[0] if clothes_hits else ""

    def _due(self, name: str, interval_s: float) -> bool:
        now = time.monotonic()
        if now - self._cooldowns.get(name, -1e9) < interval_s:
            return False
        self._cooldowns[name] = now
        return True

    def step(
        self,
        gs: Any,
        speaking: bool = False,
        waypoint: tuple[float, float, str] | None = None,
    ) -> PolicyDecision:
        if not getattr(gs, "connected", False) or gs.health <= 0:
            return PolicyDecision(reason="disconnected_or_dead")

        threats = parse_nearby_threats(gs)
        social = None
        players = [
            e for e in threats if e["type"].lower() == "player" and e["distance"] <= 35.0
        ]
        if players:
            social = min(players, key=lambda e: e["distance"])

        inv = set(gs.inventory or [])
        hands = (gs.hands_item or "").lower()

        if speaking:
            close_z = [
                e for e in threats if e["type"].lower() == "zombie" and e["distance"] <= 3.0
            ]
            if close_z and self._due("speak_defend", 4.0):
                return PolicyDecision(
                    action={"action": "attack", "params": {}}, reason="speak_defend"
                )
            if not self._speech_stop_sent and self._due("speech_hold_stop", 8.0):
                self._speech_stop_sent = True
                return PolicyDecision(action={"action": "stop", "params": {}}, reason="speech_hold")
            return PolicyDecision(reason="speaking_hold", social_player=social)
        self._speech_stop_sent = False

        blood = float(getattr(gs, "blood", 5000.0) or 5000.0)
        if (gs.bleeding or blood < 4400.0 or gs.health < 65.0) and (inv & MED_CLASSES):
            if self._due("heal", 5.0):
                return PolicyDecision(action={"action": "heal", "params": {}}, reason="heal_bleed")
        if gs.water < 300.0 and (inv & DRINK_CLASSES) and self._due("drink", 15.0):
            return PolicyDecision(action={"action": "drink", "params": {}}, reason="drink")
        if gs.energy < 300.0 and (inv & FOOD_CLASSES) and self._due("eat", 15.0):
            return PolicyDecision(action={"action": "eat", "params": {}}, reason="eat")

        close_zombies = [
            e for e in threats if e["type"].lower() == "zombie" and e["distance"] <= 7.0
        ]
        if close_zombies and self._due("defend", 2.2):
            if not hands or hands in {c.lower() for c in FOOD_DRINK_CLASSES}:
                return PolicyDecision(
                    action={"action": "equip", "params": {}}, reason="equip_threat"
                )
            return PolicyDecision(action={"action": "attack", "params": {}}, reason="defend_zombie")

        if gs.tracked_zombies_alive > 0:
            if gs.move_remaining > 2.0 and self._due("track_wait", 1.0):
                return PolicyDecision(reason="tracking_move")
            if self._due("tracked_attack", 5.0):
                return PolicyDecision(
                    action={"action": "attack", "params": {}}, reason="tracked_attack"
                )
            return PolicyDecision(reason="tracked_pursuit")

        now_m = time.monotonic()
        if now_m < self._escape_until:
            if gs.move_remaining < 3.0 and self._due("escape_step", 2.0):
                self._last_move_bearing = self._escape_bearing
                return PolicyDecision(
                    action={
                        "action": "move",
                        "params": {
                            "forward": 1.0,
                            "duration": 4.0,
                            "heading_bearing": round(self._escape_bearing, 1),
                        },
                    },
                    reason="escape_obstacle",
                    social_player=social,
                )
            return PolicyDecision(reason="escaping_obstacle", social_player=social)

        if self._is_stuck(gs, now_m) and gs.move_remaining < 4.0:
            offset = self._escape_offsets[self._escape_idx % len(self._escape_offsets)]
            self._escape_idx += 1
            self._escape_bearing = (self._last_move_bearing + offset) % 360.0
            self._escape_until = now_m + 6.5
            self._anchor_pos = (float(gs.position[0]), float(gs.position[2]))
            self._anchor_ts = now_m
            self._blocked_hits = 0
            return PolicyDecision(
                action={
                    "action": "move",
                    "params": {
                        "forward": 1.0,
                        "duration": 4.0,
                        "heading_bearing": round(self._escape_bearing, 1),
                    },
                },
                reason=f"escape_start_{int(self._escape_bearing)}",
                social_player=social,
            )

        result_txt = str(getattr(gs, "last_action_result", "") or "").lower()
        if "loot failed" in result_txt and self._last_loot_item:
            self._loot_fail_until[self._last_loot_item] = now_m + 120.0
        if "inventory full" in result_txt or "transfer refused" in result_txt:
            self._inv_full_until = now_m + 90.0

        if now_m < self._inv_full_until:
            junk = self._junk_drop_candidate(inv, hands)
            if junk and self._due("drop_junk", 8.0):
                return PolicyDecision(
                    action={"action": "drop", "params": {"item": junk}},
                    reason=f"drop_junk_{junk}",
                )

        items = parse_ground_items(gs.nearby_items)
        keep_tokens = (
            "knife",
            "axe",
            "machete",
            "crowbar",
            "bandage",
            "soda",
            "water",
            "pear",
            "apple",
            "can",
            "ammo",
            "med",
            "painkill",
            "crow",
            "shovel",
            "wrench",
            "crowbar",
            "pajka",
            "achar",
        )

        def useful(gi: GroundItem) -> bool:
            ln = gi.name.lower()
            if now_m < self._inv_full_until:
                return False
            if self._loot_fail_until.get(gi.name, 0.0) > now_m:
                return False
            if any(j in ln for j in self.JUNK_TOKENS):
                return False
            if gi.name in inv and not any(t in ln for t in keep_tokens[:10]):
                return False
            return True

        near_loot = [gi for gi in items if useful(gi) and gi.distance_m <= 14.0]
        if near_loot and self._due("loot", 4.0):
            target = min(near_loot, key=lambda g: g.distance_m)
            self._last_loot_item = target.name
            return PolicyDecision(
                action={"action": "loot", "params": {"item": target.name}},
                reason=f"loot_{target.name}",
            )

        if time.monotonic() - self._last_llm_time >= self.planner_min_interval_s:
            self._last_llm_time = time.monotonic()
            return PolicyDecision(ask_llm=True, reason="planner_due", social_player=social)

        if gs.move_remaining < 2.0 and self._due("loot_step", 4.5):
            mid_loot = [gi for gi in items if useful(gi) and 14.0 < gi.distance_m <= 38.0]
            if mid_loot:
                target = min(mid_loot, key=lambda g: g.distance_m)
                dist = max(5.0, target.distance_m - 8.0)
                self._last_move_bearing = target.bearing_deg
                return PolicyDecision(
                    action={
                        "action": "move",
                        "params": {
                            "forward": 1.0,
                            "duration": round(dist / 5.0, 2),
                            "heading_bearing": target.bearing_deg,
                        },
                    },
                    reason=f"move_to_loot_{target.name}",
                )
        if waypoint is not None and gs.move_remaining < 2.0 and self._due("travel", 4.0):
            b, _wdist, wname = waypoint
            diff = min(abs(b - self._travel_bearing), 360.0 - abs(b - self._travel_bearing))
            reversal = diff > 90.0
            committed = now_m - self._travel_commit_ts < self.travel_commit_min_s
            if reversal and committed and self._counter_blocked < 2:
                # Keep walking the committed heading; do not ping-pong.
                self._last_move_bearing = self._travel_bearing
                return PolicyDecision(
                    action={
                        "action": "move",
                        "params": {
                            "forward": 0.8,
                            "duration": 4.0,
                            "heading_bearing": round(self._travel_bearing, 1),
                        },
                    },
                    reason=f"travel_committed_{wname}",
                    social_player=social,
                )
            self._last_move_bearing = b
            self._travel_bearing = b
            self._travel_commit_ts = now_m
            return PolicyDecision(
                action={
                    "action": "move",
                    "params": {"forward": 0.8, "duration": 4.0, "heading_bearing": round(b, 1)},
                },
                reason=f"travel_{wname}",
                social_player=social,
            )
        return PolicyDecision(reason="moving_segment", social_player=social)
