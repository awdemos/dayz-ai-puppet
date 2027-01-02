"""Batched multi-bot controller: one loop reading/writing batch files for all server bots."""

from __future__ import annotations

import concurrent.futures
import json
import logging
import random
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from dayz_ai_puppet.bots.directive import AI_AGENT_CORE_DIRECTIVE, LifeTracker
from dayz_ai_puppet.bots.negotiation import (
    RelationshipBook,
    evaluate_negotiation,
    pact_move_action,
)
from dayz_ai_puppet.live.bridge import ALLOWED_BRIDGE_ACTIONS
from dayz_ai_puppet.live.planner import LivePlanner
from dayz_ai_puppet.live.policy import SurvivalPolicy, WaypointDirector
from dayz_ai_puppet.memory.experience import ExperienceMemory
from dayz_ai_puppet.server.state_client import GameState

log = logging.getLogger(__name__)

PERSONAS: dict[str, str] = {
    "Ember": "Bold and practical scavenger. Willing to trade but protective of food and water.",
    "Breeze": "Cautious and friendly survivor. Prefers avoiding infected and offering help.",
    "Hawk": "Alert hunter and scout. Direct, brief talker, interested in weapons and ammo.",
    "Sage": "Calm medic-minded survivor. Cares about health, bandages, and clean water.",
    "Flint": "Gruff but reliable scavenger. Wary of strangers at first, fair if treated well.",
    "Wren": "Curious wanderer. Talks about landmarks, routes, and trading supplies.",
    "Cove": "Relaxed coastal survivor. Optimistic, cooperative, looking for companions.",
    "Pike": "Resourceful survivalist. Talks about food, shelter, and weather.",
}

FOOD_HUE = (
    "You scavenge towns, avoid deep water and steep drops, keep your food and water up, "
    "bandage wounds quickly, and avoid unnecessary fights with other survivors."
)


def persona_decide_system(name: str, style: str) -> str:
    return (
        AI_AGENT_CORE_DIRECTIVE + "\n"
        f"Your survivor character name is {name}. Personality style: {style}\n"
        "You carry lessons from your past lives in the lessons field. Use them: avoid the "
        "places, causes, and situations that killed you before, and repeat what kept you alive.\n"
        "Return ONLY one JSON object: "
        '{"thought":"short survival reason","action":"<name>","params":{...}}\n'
        'Actions: move {"forward":0.8,"duration":3-5,"heading_bearing":0-360}, '
        'loot {"item":"ClassName"}, equip {"item":""}, attack {}, '
        'stance {"stance":"crouch|stand"}, eat {}, drink {}, heal {}, '
        'look {"yaw":-60..60}, stop {}.\n'
        "Prefer survival value over flavor. Do not repeat failed actions. JSON only, no em-dashes."
    )


def persona_social_system(name: str, style: str) -> str:
    return (
        f"You are an AI agent survivor named {name} in the game DayZ. "
        "Your main goal is staying alive and learning to survive better. "
        "Personality: " + style + "\n"
        "Speak naturally as a cautious survivor: you may cooperate, trade, and make friends, "
        "but never give up supplies or safety just to please someone. "
        "Write ONLY your spoken line: no markdown, no quotation marks, no stage directions, "
        "no em-dashes. Natural spoken English, 1 to 2 short sentences, at most 22 words total. "
        "Respond directly to what they said in a way consistent with survival."
    )


def should_bridge_spoken_text(text: str, relayed_texts: Any) -> bool:
    t = str(text or "").strip()
    if not t:
        return False
    for rt in relayed_texts:
        if t == rt or t[:70] == str(rt)[:70]:
            return False
    return True


def clean_reply(text: str) -> str:
    t = str(text or "").replace('"', "").replace("*", "").replace("\u2014", ", ")
    t = " ".join(t.split()).strip()
    if len(t) > 220:
        cut = t[:220]
        dot = cut.rfind(". ")
        t = cut[: dot + 1] if dot > 40 else cut.rstrip(",; ") + "."
    return t or "Friendly survivor here, just scavenging."


def load_exclude_ids(path: Path) -> set[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return set()
    ids = data.get("ids") if isinstance(data, dict) else data
    if not isinstance(ids, list):
        return set()
    return {str(x).strip() for x in ids if str(x).strip()}


def load_manifest(path: Path) -> list[tuple[str, str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        ids = data.get("ids") or []
        names = data.get("names") or []
        out: list[tuple[str, str]] = []
        for i, bid in enumerate(ids):
            bname = str(names[i]) if i < len(names) and names[i] else str(bid)
            out.append((str(bid), bname))
        return out
    except Exception:
        return []


def parse_nearby_players(targets: list[str]) -> list[tuple[float, str]]:
    out: list[tuple[float, str]] = []
    for s in targets or []:
        m = re.match(
            r"^Player(?::([^\s()]+))?\s*\((\d+(?:\.\d+)?)m\s+[A-Z]{1,2}\)$",
            str(s).strip(),
        )
        if m:
            tag = m.group(1) or "Player"
            out.append((float(m.group(2)), tag))
    return sorted(out, key=lambda t: t[0])


def _split_pipe(s: str) -> list[str]:
    return [x.strip() for x in str(s or "").split("|") if x.strip()]


def _split_comma(s: str) -> list[str]:
    return [x.strip() for x in str(s or "").split(",") if x.strip()]


def _arr(data: dict[str, Any], key: str, idx: int, default: Any) -> Any:
    a = data.get(key)
    if isinstance(a, list) and 0 <= idx < len(a):
        return a[idx]
    return default


def parse_batch_agents(data: dict[str, Any]) -> list[dict[str, Any]]:
    ids = data.get("ids") or []
    out: list[dict[str, Any]] = []
    for i, bid in enumerate(ids):
        bname = _arr(data, "names", i, str(bid))
        gs = GameState(
            connected=bool(_arr(data, "connected", i, 0)),
            health=float(_arr(data, "health", i, 0.0)),
            blood=float(_arr(data, "blood", i, 0.0)),
            energy=float(_arr(data, "energy", i, 0.0)),
            water=float(_arr(data, "water", i, 0.0)),
            position=(
                float(_arr(data, "posX", i, 0.0)),
                float(_arr(data, "posY", i, 0.0)),
                float(_arr(data, "posZ", i, 0.0)),
            ),
            move_remaining=float(_arr(data, "moveRemaining", i, 0.0)),
            zombies_killed=int(_arr(data, "zombiesKilled", i, 0)),
            last_seq=int(_arr(data, "lastSeq", i, 0)),
            tracked_zombies_alive=int(_arr(data, "trackedAlive", i, 0)),
            tracked_target_dist=float(_arr(data, "trackedDist", i, -1.0)),
            recent_damage=float(_arr(data, "recentDamage", i, 0.0)),
            hands_item=str(_arr(data, "handsItem", i, "")),
            stance=str(_arr(data, "stance", i, "stand")),
            last_action_result=str(_arr(data, "lastResult", i, "")),
            nearby_targets=_split_pipe(_arr(data, "nearbyTargets", i, "")),
            nearby_items=_split_pipe(_arr(data, "nearbyItems", i, "")),
            inventory=_split_comma(_arr(data, "inventory", i, "")),
        )
        out.append(
            {
                "id": str(bid),
                "name": str(bname),
                "gs": gs,
                "chat_seq": int(_arr(data, "chatSeqs", i, 0)),
            }
        )
    return out


def command_to_wire(action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    p = params or {}
    if action == "drop_trade_gift":
        return {
            "action": "drop_trade_gift",
            "param": str(p.get("item", "Pear"))[:40],
            "distance": 0.0,
            "right": 0.0,
            "yaw_delta": 0.0,
            "heading_bearing": -1.0,
        }
    act = action if action in ALLOWED_BRIDGE_ACTIONS else "stop"
    w: dict[str, Any] = {
        "action": act,
        "param": "",
        "distance": 0.0,
        "right": 0.0,
        "yaw_delta": 0.0,
        "heading_bearing": -1.0,
    }
    if act == "move":
        duration = max(0.5, min(8.0, float(p.get("duration", 3.0))))
        fwd = max(-1.0, min(1.0, float(p.get("forward", 1.0))))
        rgt = max(-1.0, min(1.0, float(p.get("right", 0.0))))
        w["distance"] = round(fwd * duration * 5.0, 3)
        w["right"] = round(rgt * duration * 5.0, 3)
        w["heading_bearing"] = round(float(p.get("heading_bearing", -1.0)), 3)
    elif act == "look":
        yaw = max(-180.0, min(180.0, float(p.get("yaw", p.get("yaw_delta", 0.0)))))
        w["action"] = "move"
        w["yaw_delta"] = round(yaw, 3)
    elif act == "stance":
        s = str(p.get("stance", "stand")).lower()
        w["param"] = s if s in ("stand", "crouch", "prone") else "stand"
    elif act in ("equip", "loot", "drop"):
        w["param"] = str(p.get("item", ""))[:60]
    elif act == "spawn_zombie":
        w["param"] = str(p.get("item", p.get("param", "")))[:60]
    return w


def build_batch_cmd(pending: dict[str, tuple[int, float, dict[str, Any]]]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ids": [],
        "seqs": [],
        "actions": [],
        "params": [],
        "distances": [],
        "rights": [],
        "yawDeltas": [],
        "headingBearings": [],
    }
    for bid, (seq, _ts, w) in pending.items():
        out["ids"].append(bid)
        out["seqs"].append(int(seq))
        out["actions"].append(w["action"])
        out["params"].append(w["param"])
        out["distances"].append(w["distance"])
        out["rights"].append(w["right"])
        out["yawDeltas"].append(w["yaw_delta"])
        out["headingBearings"].append(w["heading_bearing"])
    return out


def build_chat_out_batch(pending: dict[str, tuple[int, float, str, str]]) -> dict[str, Any]:
    out: dict[str, Any] = {"botIds": [], "toIds": [], "texts": [], "seqs": []}
    for bid, (seq, _ts, text, to_id) in pending.items():
        out["botIds"].append(bid)
        out["toIds"].append(to_id)
        out["texts"].append(text[:160])
        out["seqs"].append(int(seq))
    return out


def write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def resolve_mentioned_bot(text: str, name_to_id: dict[str, str]) -> str:
    import difflib

    low = str(text or "").lower()
    for name_low, bid in name_to_id.items():
        if re.search(r"\b" + re.escape(name_low) + r"\b", low):
            return bid
    words = [re.sub(r"[^a-z]", "", w) for w in low.split()]
    candidates = [w for w in words if len(w) >= 4]
    for name_low, bid in name_to_id.items():
        if len(name_low) >= 4 and difflib.get_close_matches(name_low, candidates, n=1, cutoff=0.78):
            return bid
    return ""


def select_social_candidate(
    entries: list[dict[str, Any]],
    my_id: str,
    pos: tuple[float, float, float],
    handled_keys: set[str],
    cooldown_ok: bool,
    directed_ok: bool,
    now_wall: float,
    human_ok: bool = False,
) -> tuple[dict[str, Any] | None, str]:
    # Passes: handshake acks, human messages, bot proposals, then bot chit-chat.
    for priority_pass in ("ack", "human", "proposal", "chat"):
        for e in entries:
            ets = float(e.get("ts", 0.0))
            if e.get("bot_id") == my_id or e.get("kind") == "ack_note":
                continue
            has_ack = bool(e.get("ack_type"))
            has_prop = bool(e.get("proposal_type"))
            bid_tmp = str(e.get("bot_id", ""))
            is_h = bid_tmp.startswith("human_") or bid_tmp == "Frost"
            if has_ack:
                pass_kind = "ack"
            elif is_h:
                pass_kind = "human"
            elif has_prop:
                pass_kind = "proposal"
            else:
                pass_kind = "chat"
            if pass_kind != priority_pass:
                continue
            key = f"{e.get('bot_id')}:{ets}"
            if key in handled_keys:
                continue
            age_s = now_wall - ets
            if age_s > 120.0 or age_s < -30.0:
                continue
            to_id = str(e.get("to_id", ""))
            to_me = to_id == my_id
            epos = e.get("pos") or []
            if epos and len(epos) >= 3 and pos != (0.0, 0.0, 0.0) and not to_me:
                dx = float(epos[0]) - pos[0]
                dz = float(epos[2]) - pos[2]
                if (dx * dx + dz * dz) ** 0.5 > 90.0:
                    continue
            bid_str = str(e.get("bot_id", ""))
            is_human_sender = bid_str.startswith("human_") or bid_str == "Frost"
            if to_me and directed_ok:
                return e, key
            if is_human_sender and (human_ok or directed_ok):
                if to_id == "" or to_me:
                    return e, key
            if to_id == "" and cooldown_ok:
                already_answered = any(
                    float(o.get("ts", 0)) > ets
                    and str(o.get("to_id", "")) == str(e.get("bot_id", ""))
                    for o in entries
                )
                if not already_answered:
                    return e, key
    return None, ""


class SocialFeed:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._entries: list[dict[str, Any]] = []
        if path.exists():
            try:
                for line in path.read_text(encoding="utf-8").splitlines()[-150:]:
                    try:
                        rec = json.loads(line)
                        if isinstance(rec, dict) and "text" in rec:
                            self._entries.append(rec)
                    except Exception:
                        continue
            except OSError:
                pass

    def post(
        self,
        bot_id: str,
        bot_name: str,
        text: str,
        to_id: str = "",
        to_name: str = "",
        pos: list[float] | None = None,
        kind: str = "say",
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        rec = {
            "ts": round(time.time(), 3),
            "bot_id": bot_id,
            "bot_name": bot_name,
            "text": text,
            "to_id": to_id,
            "to_name": to_name,
            "pos": [round(float(v), 1) for v in (pos or [])],
            "kind": kind,
        }
        for k in ("proposal_type", "proposal_item", "ack_type", "ack_item"):
            val = str((extra or {}).get(k, ""))
            if val:
                rec[k] = val
        with self._lock:
            self._entries.append(rec)
            self._entries = self._entries[-500:]
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except OSError:
                pass
        return rec

    def snapshot(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._entries[-limit:])


class BotAgent:
    def __init__(
        self, bot_id: str, name: str, settings: Any, index: int, base_dir: Path | None = None
    ) -> None:
        self.bot_id = bot_id
        self.name = name
        style = PERSONAS.get(name.split("_")[0], "Friendly, pragmatic survivor.")
        self.decide_system = persona_decide_system(name, style)
        self.social_system = persona_social_system(name, style)
        interval = settings.bots_llm_min_interval_s + random.uniform(0, 25.0) + (index % 5) * 2.0
        self.policy = SurvivalPolicy(interval)
        eo = self.policy._escape_offsets
        k = index % len(eo)
        self.policy._escape_offsets = eo[k:] + eo[:k]
        self.waypoints = WaypointDirector(rank_offset=index % 3)
        self.mode = "starting"
        self.last_said = ""
        self.last_social_ts = 0.0
        self.next_social_interval = settings.bots_social_cooldown_s + random.uniform(0, 30)
        self.handled_social_keys: set[str] = set()
        self.llm_future: concurrent.futures.Future | None = None
        self.llm_queued_at = 0.0
        self.social_future: concurrent.futures.Future | None = None
        self.social_queued_at = 0.0
        self.seq = random.randint(1, 500_000_000)
        self.chat_seq = random.randint(1, 500_000_000)
        self.book = RelationshipBook((base_dir or Path("/tmp")) / bot_id / "relationships.json")
        # Self-learning: this survivor's own deaths and successes, fed back into the planner.
        self.experience = ExperienceMemory(
            str((base_dir or Path("/tmp")) / bot_id / "experience.json")
        )
        self.was_alive = False
        self.life_start_ts = 0.0
        self.last_seen_kills = 0
        self.next_milestone_s = 1800.0
        self.last_gs: GameState | None = None
        self.social_meta: dict[str, str] = {}
        self.last_book_save = 0.0
        self.policy_last_reason = ""
        self.status: dict[str, Any] = {}

    def next_seq(self) -> int:
        self.seq = (self.seq % 2_000_000_000) + 1
        return self.seq


class BotAdminServer:
    def __init__(
        self, port: int, status_fn, feed: SocialFeed, agents_getter, human_say_cb=None
    ) -> None:
        self.port = port
        self.status_fn = status_fn
        self.feed = feed
        self.agents_getter = agents_getter
        self.human_say_cb = human_say_cb
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _json(self, code: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                if self.path.startswith("/status") or self.path.startswith("/bots"):
                    self._json(200, outer.status_fn())
                else:
                    self._json(404, {"ok": False, "error": "not found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    self._json(400, {"ok": False, "error": "invalid json"})
                    return
                if self.path in ("/speak", "/bots/speak"):
                    key = str(data.get("bot", "")).strip()
                    text = " ".join(str(data.get("text", "")).split()).strip()
                    target = None
                    for ag in outer.agents_getter().values():
                        if ag.bot_id == key or ag.name.lower() == key.lower():
                            target = ag
                            break
                    if target is None:
                        self._json(404, {"ok": False, "error": f"bot not found: {key}"})
                        return
                    if not text:
                        self._json(400, {"ok": False, "error": "text required"})
                        return
                    pos = (target.status or {}).get("position", [])
                    rec = outer.feed.post(target.bot_id, target.name, text[:220], pos=list(pos))
                    target.last_said = text[:220]
                    self._json(200, {"ok": True, "posted": rec})
                    return
                if self.path == "/human_say" and outer.human_say_cb is not None:
                    text = " ".join(str(data.get("text", "")).split()).strip()
                    if not text:
                        self._json(400, {"ok": False, "error": "text required"})
                        return
                    res = outer.human_say_cb(data)
                    self._json(200, res)
                    return
                self._json(404, {"ok": False, "error": "not found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()


class BotSupervisor:
    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self.base_dir = Path(settings.bots_base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.batch_state_path = self.base_dir / "bots_state.json"
        self.batch_cmd_path = self.base_dir / "bots_cmd.json"
        self.feed = SocialFeed(self.base_dir / "social.jsonl")
        self.agents: dict[str, BotAgent] = {}
        self._pending: dict[str, tuple[int, float, dict[str, Any]]] = {}
        self._llm_futures: dict[str, concurrent.futures.Future] = {}
        self._social_futures: dict[str, concurrent.futures.Future] = {}
        self.exec_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=max(2, int(settings.bots_llm_workers)),
            thread_name_prefix="bots-llm",
        )
        self.planner = LivePlanner(settings, compact=True)
        self._lock = threading.Lock()
        self._running = True
        self._last_good_state: dict[str, Any] = {}
        self._sim_rate = 1.0
        self._sim_ticks_per_s = 4.0
        self._sim_prev: tuple[float, float, float] | None = None
        self._sim_window: list[tuple[float, float, float]] = []
        self._social_tokens = 2.0
        self._social_last_refill = time.monotonic()
        self._last_metrics_ts = 0.0
        self._metrics_path = self.base_dir / "metrics.jsonl"
        self.chat_out_path = self.base_dir / "chat_out.json"
        self.human_inbox_path = self.base_dir.parent / "human_inbox.json"
        self._pending_chat: dict[str, tuple[int, float, str, str]] = {}
        self._last_human_inbox_seq = 0
        self._frost_pos: tuple[float, float, float] | None = None
        self._frost_voice_offsets: dict[str, int] = {}
        self._last_frost_poll = 0.0
        self._pos_by_id: dict[str, tuple[float, float, float]] = {}
        self._label_by_id: dict[str, str] = {}
        self._last_save_books = 0.0
        self.life_tracker = LifeTracker(
            self.base_dir / "active_lives.json",
            self.base_dir / "life_history.jsonl",
        )
        self._alive_seconds: dict[str, float] = {}
        self._kills_at_life_start: dict[str, int] = {}
        import collections

        self._relayed_texts: collections.deque = collections.deque(maxlen=60)
        self._relay_exec = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="bot-voice-relay"
        )
        self._last_voice_relay = 0.0
        self.admin = BotAdminServer(
            settings.bots_admin_port,
            self.build_status,
            self.feed,
            lambda: self.agents,
            human_say_cb=self.inject_human_message,
        )

    def _read_batch_state(self) -> dict[str, Any]:
        for attempt in range(3):
            try:
                if not self.batch_state_path.exists():
                    return self._last_good_state
                data = json.loads(self.batch_state_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "ids" in data:
                    self._last_good_state = data
                    return data
            except (json.JSONDecodeError, OSError):
                time.sleep(0.08 * (attempt + 1))
        return self._last_good_state

    def _update_sim_telemetry(self, batch: dict[str, Any]) -> None:
        now = time.time()
        mt = float(batch.get("moveTicks", 0))
        st = float(batch.get("serverTimeMs", 0.0))
        if self._sim_window and (mt < self._sim_window[-1][1] or st < self._sim_window[-1][2]):
            self._sim_window.clear()
        self._sim_window.append((now, mt, st))
        self._sim_window = [s for s in self._sim_window if now - s[0] <= 20.0]
        if len(self._sim_window) >= 3:
            t0, m0, s0 = self._sim_window[0]
            dt_wall = now - t0
            if dt_wall >= 10.0:
                self._sim_ticks_per_s = (mt - m0) / dt_wall
                ds_ms = st - s0
                self._sim_rate = max(0.0, ds_ms / (dt_wall * 1000.0))
        self._sim_prev = (now, mt, st)

    def _llm_pool_stats(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for url, s in self.planner.endpoint_stats.items():
            calls = max(1, int(s.get("calls", 0)))
            ok_n = max(1, int(s.get("ok", 0)))
            rem_open = max(0.0, self.planner._open_until.get(url, 0.0) - time.monotonic())
            out[url] = {
                "calls": int(s.get("calls", 0)),
                "ok": int(s.get("ok", 0)),
                "fail": int(s.get("fail", 0)),
                "avg_ms": round(float(s.get("total_ms", 0.0)) / calls, 1),
                "avg_ok_ms": round(float(s.get("ok_ms", 0.0)) / ok_n, 1) if s.get("ok", 0) else 0.0,
                "circuit_open_s": round(rem_open, 1),
            }
        return out

    def build_status(self) -> dict[str, Any]:
        with self._lock:
            bots = {
                bid: (ag.status or {"bot_id": bid, "name": ag.name, "mode": ag.mode})
                for bid, ag in self.agents.items()
            }
        now_wall = time.time()
        with self._lock:
            for bid, ag in self.agents.items():
                entry = bots.get(bid) or {}
                entry["relationships"] = ag.book.summary(now_wall)
                ap = ag.book.active_alliance_partner(now_wall)
                entry["active_alliance"] = ag.book.get(ap).label if ap else ""
        return {
            "ts": round(time.time(), 3),
            "count": len(bots),
            "survival_stats": self.life_tracker.stats(time.time(), set(self._alive_seconds.keys())),
            "sim_rate": round(self._sim_rate, 4),
            "server_move_ticks_per_s": round(self._sim_ticks_per_s, 3),
            "pending_cmds": len(self._pending),
            "llm_inflight": len(self._llm_futures),
            "social_inflight": len(self._social_futures),
            "llm_pool": self._llm_pool_stats(),
            "bots": bots,
            "social": self.feed.snapshot(limit=30),
        }

    def _sync_agents(self, parsed: list[dict[str, Any]]) -> None:
        with self._lock:
            desired_ids = {p["id"] for p in parsed}
            for bid in list(self.agents.keys()):
                if bid not in desired_ids:
                    self.agents.pop(bid)
                    self._pending.pop(bid, None)
            for i, p in enumerate(parsed):
                bid, name = p["id"], p["name"]
                if bid not in self.agents or self.agents[bid].name != name:
                    self.agents[bid] = BotAgent(bid, name, self.settings, i, self.base_dir)

    def _peer_distances(self, my_id: str, pos: tuple[float, ...]) -> list[tuple[float, str]]:
        with self._lock:
            items = [
                (ag.name, ag.status.get("position") or [])
                for bid, ag in self.agents.items()
                if bid != my_id
            ]
        res: list[tuple[float, str]] = []
        for name, p in items:
            if len(p) >= 3:
                d = ((float(p[0]) - pos[0]) ** 2 + (float(p[2]) - pos[2]) ** 2) ** 0.5
                res.append((d, name))
        return res

    def _guess_peer_name(self, my_id: str, pos: tuple[float, ...], reported_d: float) -> str:
        best = "another survivor"
        best_err = 999.0
        for d, name in self._peer_distances(my_id, pos):
            err = abs(d - reported_d)
            if err < best_err and err < 7.0:
                best_err = err
                best = name
        return best

    def _queue_action(self, ag: BotAgent, action: dict[str, Any], force: bool = False) -> None:
        now_m = time.monotonic()
        pend = self._pending.get(ag.bot_id)
        if pend is not None and not force and now_m - pend[1] < 4.0:
            return
        w = command_to_wire(str(action.get("action", "stop")), action.get("params") or {})
        self._pending[ag.bot_id] = (ag.next_seq(), now_m, w)

    @staticmethod
    def _infer_death_cause(gs: GameState) -> str:
        targets = " ".join(gs.nearby_targets or []).lower()
        if gs.bleeding and gs.blood < 3000:
            return "blood loss"
        if "zombie" in targets or "infected" in targets:
            return "infected"
        if gs.recent_damage > 0 and "player" in targets:
            return "another survivor"
        if gs.water <= 5:
            return "dehydration"
        if gs.energy <= 5:
            return "starvation"
        return "unknown injuries"

    def _note_experience(self, ag: BotAgent, gs: GameState, is_up: bool, alive_s: float) -> None:
        """Record this life's outcomes so future planner calls learn from them."""
        if is_up:
            ag.was_alive = True
            ag.last_gs = gs
            if not ag.life_start_ts:
                ag.life_start_ts = time.time()
                # Align the milestone grid to this life's elapsed time so long
                # lives do not retroactively record one milestone per tick, and
                # baseline kills so pre-existing counters are not re-recorded.
                ag.next_milestone_s = (int(alive_s) // 1800 + 1) * 1800.0
                ag.last_seen_kills = gs.zombies_killed
            if gs.zombies_killed > ag.last_seen_kills:
                n = gs.zombies_killed - ag.last_seen_kills
                ag.experience.record_success(
                    "kill",
                    gs.position,
                    f"Fought off {n} infected near ({gs.position[0]:.0f},{gs.position[2]:.0f}) "
                    "while scavenging; keep distance and keep moving",
                )
                ag.last_seen_kills = gs.zombies_killed
            if alive_s >= ag.next_milestone_s:
                mins = int(alive_s // 60)
                ag.experience.record_success(
                    "survive",
                    gs.position,
                    f"Survived {mins} minutes around ({gs.position[0]:.0f},{gs.position[2]:.0f}); "
                    "this route and loot routine works",
                )
                ag.next_milestone_s += 1800.0
        elif ag.was_alive:
            ag.was_alive = False
            # Death-state gs carries the terminal vitals; fall back to last alive
            # state when the server stopped reporting (disconnect).
            prev = gs if gs.connected else (ag.last_gs or gs)
            cause = self._infer_death_cause(prev)
            mins = int((time.time() - ag.life_start_ts) / 60) if ag.life_start_ts else 0
            ag.experience.record_death(
                cause,
                prev.position,
                lesson_learned=(
                    f"Died of {cause} after {mins} min near "
                    f"({prev.position[0]:.0f},{prev.position[2]:.0f}); avoid this spot and "
                    "situation, play more cautiously here"
                ),
            )
            ag.life_start_ts = 0.0
            ag.last_seen_kills = gs.zombies_killed
            ag.next_milestone_s = 1800.0

    def _lesson_lines(self, ag: BotAgent, gs: GameState, limit: int = 5) -> list[str]:
        lines: list[str] = []
        seen: set[str] = set()
        deaths = [x for x in ag.experience.lessons if x.event_type == "death"][-2:]
        nearby = ag.experience.get_relevant_lessons(gs.position, limit=limit, max_distance=900.0)
        for lesson in deaths + nearby:
            s = str(lesson.summary).strip()
            if not s or s in seen:
                continue
            seen.add(s)
            lines.append(f"{lesson.event_type}: {s}")
            if len(lines) >= limit:
                break
        return lines

    def _tick_agent_policy(
        self,
        ag: BotAgent,
        gs: GameState,
        ally_target: tuple[str, tuple[float, float, float]] | None = None,
    ) -> str:
        wname, _wx, _wz, wbearing, wdist = ag.waypoints.target_for(gs.position)
        wp = (wbearing, wdist, wname)
        if ally_target is not None:
            label, apos = ally_target
            import math as _math

            dx, dz = apos[0] - gs.position[0], apos[2] - gs.position[2]
            dist_a = _math.hypot(dx, dz)
            if dist_a > 6.0:
                b_ang = _math.degrees(_math.atan2(dx, dz)) % 360.0
                wname = f"ally_{label}"
                wp = (b_ang, dist_a, wname)
        dec = ag.policy.step(gs, speaking=False, waypoint=wp)
        ag.policy_last_reason = dec.reason
        mode = f"policy:{dec.reason}"
        if dec.action is not None:
            self._queue_action(ag, dec.action)
        if (
            dec.ask_llm
            and ag.llm_future is None
            and len(self._llm_futures) < int(self.settings.bots_llm_workers)
        ):
            extra = {
                "wp": wname,
                "wp_m": round(wdist),
                "wp_b": round(wbearing),
                "alive_s": round(self._alive_seconds.get(ag.bot_id, 0.0)),
            }
            lessons = self._lesson_lines(ag, gs)
            if lessons:
                extra["lessons"] = lessons
            user_json = json.dumps(
                {"state": self.planner.state_summary(gs, extra)}, ensure_ascii=False
            )
            ag.llm_future = self.exec_pool.submit(
                self.planner._call, ag.decide_system, user_json, 170
            )
            ag.llm_queued_at = time.monotonic()

        if ag.llm_future is not None and ag.llm_future.done():
            fut = ag.llm_future
            ag.llm_future = None
            try:
                text = fut.result()
                m = re.search(r"\{.*\}", text, flags=re.S)
                act_data = json.loads(m.group(0)) if m else {}
                act = str(act_data.get("action", "")).lower()
                params = act_data.get("params") if isinstance(act_data.get("params"), dict) else {}
                if act in ALLOWED_BRIDGE_ACTIONS:
                    if act == "move" and "heading_bearing" not in params:
                        params = dict(params, heading_bearing=round(wbearing, 1))
                    policy_busy = dec.action is not None and dec.action.get("action") == "move"
                    if not (policy_busy and act == "move"):
                        self._queue_action(ag, {"action": act, "params": params})
                        mode = f"llm:{act}"
            except Exception as exc:
                log.debug("bot %s LLM decide failed: %s", ag.bot_id, exc)
        return mode

    def _is_human_tag(self, tag: str) -> bool:
        return tag == "Frost" or tag.startswith("human_")

    def inject_human_message(self, data: dict[str, Any]) -> dict[str, Any]:
        text = " ".join(str(data.get("text", "")).split()).strip()[:180]
        name = str(data.get("from", "Survivor")).strip() or "Survivor"
        hid = str(data.get("id", "")).strip() or f"human_{name}"
        to_bot = str(data.get("to_bot", "")).strip()
        to_id = ""
        if to_bot:
            for bid, ag in self.agents.items():
                if bid == to_bot or ag.name.lower() == to_bot.lower():
                    to_id = bid
                    break
        if not to_id:
            name_map = {ag.name.split("_")[0].lower(): bid for bid, ag in self.agents.items()}
            to_id = resolve_mentioned_bot(text, name_map)
        try:
            x = float(data.get("x", 0.0) or 0.0)
            z = float(data.get("z", 0.0) or 0.0)
            pos = [x, 6.0, z] if (x or z) else list(self._frost_pos or (0.0, 0.0, 0.0))
        except Exception:
            pos = list(self._frost_pos or (0.0, 0.0, 0.0))
        rec = self.feed.post(hid, name, text, to_id=to_id, pos=pos, kind="human_chat")
        if len(pos) >= 3:
            self._pos_by_id[hid] = (float(pos[0]), float(pos[1]), float(pos[2]))
        self._label_by_id[hid] = name
        return {"ok": True, "posted": rec}

    def _read_human_inbox(self) -> None:
        if not self.human_inbox_path.exists():
            return
        try:
            data = json.loads(self.human_inbox_path.read_text(encoding="utf-8"))
        except Exception:
            return
        seqs = data.get("seqs") or []
        if seqs and max(seqs) < self._last_human_inbox_seq:
            self._last_human_inbox_seq = 0
        for i, sq in enumerate(seqs):
            if int(sq) <= self._last_human_inbox_seq:
                continue
            sender = str(_arr(data, "senders", i, "human_unknown"))
            name = str(_arr(data, "names", i, sender))
            text = str(_arr(data, "texts", i, "")).strip()
            if not text:
                continue
            pos = [float(_arr(data, "xs", i, 0.0)), 6.0, float(_arr(data, "zs", i, 0.0))]
            name_map = {ag.name.split("_")[0].lower(): bid for bid, ag in self.agents.items()}
            target_bot_id = resolve_mentioned_bot(text, name_map)
            self.feed.post(sender, name, text, to_id=target_bot_id, pos=pos, kind="human_chat")
            self._pos_by_id[sender] = (pos[0], pos[1], pos[2])
            self._label_by_id[sender] = name
            log.info("In-game human chat %s: %s", name, text)
        if seqs:
            self._last_human_inbox_seq = max(int(s) for s in seqs)

    def _poll_frost_bridge(self) -> None:
        import glob

        now = time.time()
        if now - self._last_frost_poll < 2.5:
            return
        self._last_frost_poll = now
        main_state = self.base_dir.parent / "state.json"
        try:
            if main_state.exists() and time.time() - main_state.stat().st_mtime < 10.0:
                md = json.loads(main_state.read_text(encoding="utf-8"))
                pos = md.get("position") or []
                if md.get("connected") and len(pos) >= 3 and pos[0] != 0:
                    self._frost_pos = (float(pos[0]), float(pos[1]), float(pos[2]))
        except Exception:
            pass
        if self._frost_pos is not None:
            self._pos_by_id["Frost"] = self._frost_pos
            self._label_by_id["Frost"] = "Frost"

        # Bridge new Frost voice transcripts (heard and spoken) so nearby bots hear voice chat.
        files = sorted(
            glob.glob("/tmp/dayz-voice-*/voice_history.jsonl"),
            key=lambda p: Path(p).stat().st_mtime if Path(p).exists() else 0,
            reverse=True,
        )
        active_files = files[:2]
        for fp in active_files:
            p = Path(fp)
            try:
                sz = p.stat().st_size
            except OSError:
                continue
            if fp not in self._frost_voice_offsets:
                self._frost_voice_offsets[fp] = sz
                continue
            off = self._frost_voice_offsets[fp]
            if sz < off:
                off = 0
            if sz == off:
                continue
            try:
                with p.open("r", encoding="utf-8") as fh:
                    fh.seek(off)
                    chunk = fh.read()
                    self._frost_voice_offsets[fp] = fh.tell()
            except OSError:
                continue
            if self._frost_pos is None:
                continue
            for line in chunk.splitlines():
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                kind = rec.get("kind")
                text = str(rec.get("text", "")).strip()
                if kind == "spoken" and not should_bridge_spoken_text(text, self._relayed_texts):
                    continue
                if kind in ("heard", "spoken") and len(text) >= 4:
                    self.feed.post(
                        "Frost",
                        "Frost",
                        text[:180],
                        to_id="",
                        pos=list(self._frost_pos),
                        kind="human_voice",
                    )

    def _resolve_label(self, tag: str) -> str:
        if tag in self.agents:
            return self.agents[tag].name
        if tag in self._label_by_id:
            return self._label_by_id[tag]
        if tag.startswith("human_"):
            return tag.replace("human_", "")
        return tag or "another survivor"

    def _queue_trade_drop(self, ag: BotAgent, item: str, speaker_id: str, now: float) -> bool:
        if not item:
            return False
        marker = f"{speaker_id}:{int(now)}:{item}"
        rel = ag.book.get(speaker_id)
        if marker in rel.executed_trades:
            return False
        ag.book.mark_trade_executed(speaker_id, marker)
        self._queue_action(ag, {"action": "drop_trade_gift", "params": {"item": item}}, force=True)
        return True

    def _queue_game_chat(self, ag: BotAgent, text: str, to_id: str) -> None:
        now_m = time.monotonic()
        pend = self._pending_chat.get(ag.bot_id)
        if pend is not None and now_m - pend[1] < 6.0:
            # Keep an undelivered queued line rather than dropping it entirely unless stale.
            return
        ag.chat_seq += 1
        deliver_to = to_id if self._is_human_tag(to_id) else ""
        self._pending_chat[ag.bot_id] = (ag.chat_seq, now_m, text[:150], deliver_to)

    def _relay_bot_voice(self, bot_name: str, text: str) -> None:
        if not getattr(self.settings, "bots_voice_relay", True):
            return
        now_m = time.monotonic()
        if now_m - self._last_voice_relay < 6.0:
            return
        self._last_voice_relay = now_m
        self._relayed_texts.append(text)
        url = str(getattr(self.settings, "bots_voice_relay_url", "http://127.0.0.1:8765/speak"))

        def _post() -> None:
            try:
                body = json.dumps({"text": text[:200]}).encode("utf-8")
                req = urllib.request.Request(
                    url, data=body, headers={"Content-Type": "application/json"}
                )
                urllib.request.urlopen(req, timeout=5).read()
            except Exception as exc:
                log.debug("voice relay failed: %s", exc)

        import urllib.request

        self._relay_exec.submit(_post)

    def _tick_social_for_agent(self, ag: BotAgent, gs: GameState) -> None:
        now_m = time.monotonic()
        now_w = time.time()
        self._social_tokens = min(
            2.0,
            self._social_tokens
            + (now_m - self._social_last_refill) * float(self.settings.bots_social_rate_per_s),
        )
        self._social_last_refill = now_m

        if ag.social_future is not None:
            if ag.social_future.done():
                fut = ag.social_future
                meta = dict(ag.social_meta)
                ag.social_future = None
                ag.social_meta = {}
                try:
                    text = clean_reply(fut.result())
                except Exception as exc:
                    log.debug("bot %s negotiation LLM failed: %s", ag.bot_id, exc)
                    return
                to_id = meta.get("to_id", "")
                extra = {
                    "proposal_type": meta.get("proposal_type", ""),
                    "proposal_item": meta.get("proposal_item", ""),
                    "ack_type": meta.get("ack_type", ""),
                    "ack_item": meta.get("ack_item", ""),
                }
                kind = meta.get("kind", "say")
                self.feed.post(
                    ag.bot_id,
                    ag.name,
                    text,
                    to_id=to_id,
                    to_name=meta.get("to_name", ""),
                    pos=list(gs.position),
                    kind=kind,
                    extra=extra,
                )
                ag.last_said = text
                ag.last_social_ts = now_m
                if meta.get("book_target"):
                    ag.book.record_turn(meta["book_target"], ag.name, text, now_w)
                if to_id and self._is_human_tag(to_id):
                    self._queue_game_chat(ag, text, to_id)
                    self._relay_bot_voice(ag.name, text)
                elif kind != "ack_note" and self._frost_pos is not None:
                    dx = gs.position[0] - self._frost_pos[0]
                    dz = gs.position[2] - self._frost_pos[2]
                    if (dx * dx + dz * dz) ** 0.5 <= 95.0:
                        self._queue_game_chat(ag, text, "")
            return

        max_inflight = int(self.settings.bots_social_max_inflight)
        if len(self._social_futures) >= max_inflight:
            return

        cooldown_ok = now_m - ag.last_social_ts > ag.next_social_interval
        directed_ok = now_m - ag.last_social_ts > 20.0
        cand, key = select_social_candidate(
            self.feed.snapshot(limit=150),
            ag.bot_id,
            gs.position,
            ag.handled_social_keys,
            cooldown_ok,
            directed_ok,
            now_w,
            human_ok=(now_m - ag.last_social_ts > 5.0),
        )

        # Gate token budget before mutating relationship state for initiative messages.
        if cand is None and self._social_tokens < 1.0:
            return

        decision: dict[str, Any] | None = None
        to_id = ""
        to_name = ""
        book_target = ""
        context_extra = ""
        speaker_text = ""

        if cand is not None and key:
            sender_id = str(cand.get("bot_id", ""))
            if self._is_human_tag(sender_id):
                sender_label = self._resolve_label(sender_id)
            else:
                sender_label = str(cand.get("bot_name", sender_id))
            to_id = sender_id
            to_name = sender_label
            book_target = sender_id
            speaker_text = str(cand.get("text", ""))
            cpos = cand.get("pos") or []
            if len(cpos) >= 3 and (cpos[0] or cpos[2]):
                self._pos_by_id[sender_id] = (float(cpos[0]), float(cpos[1]), float(cpos[2]))
            ag.book.note_seen(sender_id, sender_label, now_w)
            ag.book.record_turn(sender_id, sender_label, speaker_text, now_w)
            ag.handled_social_keys.add(key)
            is_human = self._is_human_tag(sender_id)
            decision = evaluate_negotiation(
                ag.book,
                sender_id,
                sender_label,
                speaker_text,
                gs.inventory,
                now_w,
                proposal_type=str(cand.get("proposal_type", "")),
                proposal_item=str(cand.get("proposal_item", "")),
                ack_type=str(cand.get("ack_type", "")),
                ack_item=str(cand.get("ack_item", "")),
                is_human=is_human,
            )
            if decision.get("apply_pact_now"):
                trade_item = str(decision.get("trade_item", ""))
                self._queue_trade_drop(ag, trade_item, sender_id, now_w)
        elif cooldown_ok:
            players = [
                (d, tag)
                for d, tag in parse_nearby_players(list(gs.nearby_targets or []))
                if d <= 35.0 and tag != "Player" and (not self._is_human_tag(tag) or d <= 25.0)
            ]
            if not players:
                return
            dist, tag = players[0]
            to_id = tag
            to_name = self._resolve_label(tag)
            book_target = tag
            ag.book.note_seen(tag, to_name, now_w)
            decision = evaluate_negotiation(
                ag.book, tag, to_name, "", gs.inventory, now_w, is_human=False, initiative=True
            )
            context_extra = f"You are within sight of {to_name} about {dist:.0f} meters away."
        else:
            return

        dec_kind = decision["decision"]
        is_terminal_ack = dec_kind.startswith("confirmed_") or dec_kind == "proposal_declined"
        label_target = to_name
        trust_val = decision.get("trust", 12.0)
        pact_now = ag.book.active_pact(book_target, now_w) or "none"
        trade_item_txt = str(decision.get("trade_item", "") or "supplies")
        prop_item_txt = str(decision.get("proposal_item", "") or "supplies")
        briefs = {
            "accept_alliance": (
                f"You just agreed to ally with {label_target}. Say you will stick "
                "together and share supplies."
            ),
            "confirmed_alliance": f"{label_target} agreed to ally. Confirm it briefly.",
            "propose_alliance": f"Propose an alliance to {label_target}: travel together.",
            "refresh_alliance": f"Brief check-in with your ally {label_target} on next steps.",
            "accept_non_aggression": f"You agreed to a truce with {label_target}. Reassure them.",
            "confirmed_non_aggression": f"{label_target} accepted your truce. Acknowledge peace.",
            "propose_non_aggression": f"Offer a peaceful truce to {label_target}: no fighting.",
            "accept_trade": (
                f"You dropped {trade_item_txt} for {label_target} in a trade. "
                "Tell them it is on the ground for them and what you hope for in return."
            ),
            "confirmed_trade": f"{label_target} accepted your trade. Confirm briefly.",
            "propose_trade": f"Offer {prop_item_txt} to trade with {label_target}.",
            "decline_alliance": f"Tell {label_target} kindly you are not ready to ally yet.",
            "decline_trade": "Politely decline trading: you have nothing spare now.",
            "proposal_declined": f"{label_target} declined. Accept gracefully and stay friendly.",
            "chat": f"Reply naturally to {label_target}. Mention supplies or plans.",
        }
        brief = briefs.get(dec_kind, f"Respond naturally to {label_target}.")
        history = ag.book.history_text(book_target, limit=6)
        ctx = context_extra or f"They just said: {speaker_text!r}"
        user_prompt = (
            f"Decision to express: {brief}\n"
            f"Trust toward {label_target}: {trust_val:.0f}/100. Active pact: {pact_now}.\n"
            f"Situation: {ctx}\n"
            f"Recent conversation:\n{history}\n"
            "Write only your 1-2 short sentences (at most 22 words total)."
        )

        ag.next_social_interval = self.settings.bots_social_cooldown_s + random.uniform(0, 18)
        ag.social_meta = {
            "to_id": to_id,
            "to_name": to_name,
            "book_target": book_target,
            "proposal_type": decision.get("proposal_type", ""),
            "proposal_item": decision.get("proposal_item", ""),
            "ack_type": decision.get("ack_type", ""),
            "ack_item": decision.get("trade_item", ""),
            "kind": "ack_note" if is_terminal_ack else "say",
        }
        ag.social_future = self.exec_pool.submit(
            self.planner._call, ag.social_system, user_prompt, 85
        )
        ag.social_queued_at = now_m
        if ag.book.dirty:
            ag.book.save()
            ag.last_book_save = now_m

    def run(self) -> None:
        self.admin.start()
        loop_s = max(0.4, float(self.settings.bots_loop_s))
        try:
            while self._running:
                t0 = time.monotonic()
                batch = self._read_batch_state()
                self._update_sim_telemetry(batch)
                parsed = parse_batch_agents(batch) if batch else []
                excluded = load_exclude_ids(Path(self.settings.bots_exclude_file))
                if excluded:
                    parsed = [p for p in parsed if p["id"] not in excluded]
                for p in parsed:
                    gs_p: GameState = p["gs"]
                    if gs_p.connected:
                        self._pos_by_id[p["id"]] = gs_p.position
                        self._label_by_id[p["id"]] = p["name"]
                self._sync_agents(parsed)
                self._read_human_inbox()
                self._poll_frost_bridge()

                # Ack pending commands from server lastSeq telemetry.
                now_m = time.monotonic()
                for p in parsed:
                    cpq = self._pending_chat.get(p["id"])
                    if cpq is not None and int(p.get("chat_seq", 0)) >= cpq[0]:
                        self._pending_chat.pop(p["id"], None)
                    ag = self.agents.get(p["id"])
                    if ag is None:
                        continue
                    gs: GameState = p["gs"]
                    pend = self._pending.get(ag.bot_id)
                    if pend is not None and (gs.last_seq >= pend[0] or now_m - pend[1] > 20.0):
                        self._pending.pop(ag.bot_id, None)

                    alive_s = self.life_tracker.update(
                        ag.bot_id, gs.connected, gs.health > 0, gs.position, time.time()
                    )
                    is_up = gs.connected and gs.health > 0
                    self._alive_seconds[ag.bot_id] = alive_s if is_up else -1.0
                    self._note_experience(ag, gs, is_up, alive_s)
                    if not gs.connected or gs.health <= 0:
                        mode = "waiting_respawn_or_boot"
                    else:
                        ally_id = ag.book.active_alliance_partner(time.time())
                        ally_pos = self._pos_by_id.get(ally_id) if ally_id else None
                        prev_reason = ag.policy_last_reason
                        ally_t = (
                            (ag.book.get(ally_id).label, ally_pos)
                            if (ally_id and ally_pos)
                            else None
                        )
                        mode = self._tick_agent_policy(ag, gs, ally_t)
                        pm = pact_move_action(gs, ally_pos, follow_dist_m=16.0)
                        if (
                            pm is not None
                            and pm.get("action") == "move"
                            and prev_reason
                            not in (
                                "heal_bleed",
                                "drink",
                                "eat",
                                "defend_zombie",
                            )
                        ):
                            self._queue_action(ag, pm)
                            mode = f"ally_follow:{ag.book.get(ally_id).label}"
                    ag.mode = mode
                    ag.status = {
                        "bot_id": ag.bot_id,
                        "name": ag.name,
                        "ts": round(time.time(), 3),
                        "connected": gs.connected,
                        "alive_s": round(alive_s, 0),
                        "health": round(gs.health, 1),
                        "blood": round(gs.blood, 0),
                        "energy": round(gs.energy, 1),
                        "water": round(gs.water, 1),
                        "position": [round(v, 1) for v in gs.position],
                        "hands_item": gs.hands_item,
                        "inventory": list(gs.inventory[:20]),
                        "zombies_killed": gs.zombies_killed,
                        "nearby_targets": list(gs.nearby_targets or [])[:8],
                        "last_action_result": gs.last_action_result,
                        "last_said": ag.last_said,
                        "mode": mode,
                        "lessons": len(ag.experience.lessons),
                        "deaths": sum(1 for x in ag.experience.lessons if x.event_type == "death"),
                    }
                    if gs.connected and gs.health > 0:
                        self._tick_social_for_agent(ag, gs)

                write_json_atomic(self.batch_cmd_path, build_batch_cmd(self._pending))
                write_json_atomic(self.chat_out_path, build_chat_out_batch(self._pending_chat))

                if time.time() - self._last_metrics_ts >= 5.0:
                    self._last_metrics_ts = time.time()
                    st = self.build_status()
                    pool = st["llm_pool"]
                    ok_tot = sum(v["ok"] for v in pool.values())
                    fail_tot = sum(v["fail"] for v in pool.values())
                    try:
                        with self._metrics_path.open("a", encoding="utf-8") as fh:
                            fh.write(
                                json.dumps(
                                    {
                                        "ts": st["ts"],
                                        "bots": st["count"],
                                        "sim_rate": st["sim_rate"],
                                        "sim_ticks_per_s": st["server_move_ticks_per_s"],
                                        "llm_ok_total": ok_tot,
                                        "llm_fail_total": fail_tot,
                                        "llm_inflight": st["llm_inflight"],
                                        "social_inflight": st["social_inflight"],
                                        "pending_cmds": st["pending_cmds"],
                                        "pool": pool,
                                    }
                                )
                                + "\n"
                            )
                    except OSError:
                        pass

                elapsed = time.monotonic() - t0
                time.sleep(max(0.1, loop_s - elapsed))
        finally:
            self.stop()

    def stop(self) -> None:
        self._running = False
        self.admin.stop()
        self.exec_pool.shutdown(wait=False, cancel_futures=True)
        self._relay_exec.shutdown(wait=False, cancel_futures=True)
