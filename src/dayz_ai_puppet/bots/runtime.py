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

from dayz_ai_puppet.live.bridge import ALLOWED_BRIDGE_ACTIONS
from dayz_ai_puppet.live.planner import LivePlanner
from dayz_ai_puppet.live.policy import SurvivalPolicy, WaypointDirector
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
    base = (
        f"Your survivor name is {name}. Personality: {style}\n"
        f"{FOOD_HUE}\n"
        'Return ONLY one JSON object: {"thought":"short reason","action":"<name>","params":{...}}\n'
        "Actions: move {\"forward\":0.8,\"duration\":3-5,\"heading_bearing\":0-360}, "
        "loot {\"item\":\"ClassName\"}, equip {\"item\":\"\"}, attack {}, "
        "stance {\"stance\":\"crouch|stand\"}, "
        "eat {}, drink {}, heal {}, look {\"yaw\":-60..60}, stop {}.\n"
        "Do not repeat a failed action. JSON only, plain text, no em-dashes."
    )
    return base


def persona_social_system(name: str, style: str) -> str:
    return (
        f"You are a survivor in DayZ named {name}. Personality: {style}\n"
        "Write ONLY your spoken line: no markdown, no quotation marks, no stage directions, "
        "no em-dashes. Natural spoken English, 1 to 2 short sentences, at most 22 words total. "
        "Respond directly and specifically to what the other survivor said."
    )


def clean_reply(text: str) -> str:
    t = str(text or "").replace('"', "").replace("*", "").replace("\u2014", ", ")
    t = " ".join(t.split()).strip()
    if len(t) > 220:
        cut = t[:220]
        dot = cut.rfind(". ")
        t = cut[: dot + 1] if dot > 40 else cut.rstrip(",; ") + "."
    return t or "Friendly survivor here, just scavenging."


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
        m = re.match(r"^Player\s*\((\d+(?:\.\d+)?)m\s+[A-Z]{1,2}\)$", str(s).strip())
        if m:
            out.append((float(m.group(1)), str(s).strip()))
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
        out.append({"id": str(bid), "name": str(bname), "gs": gs})
    return out


def command_to_wire(action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    p = params or {}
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


def write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def select_social_candidate(
    entries: list[dict[str, Any]],
    my_id: str,
    pos: tuple[float, float, float],
    handled_keys: set[str],
    cooldown_ok: bool,
    directed_ok: bool,
    now_wall: float,
) -> tuple[dict[str, Any] | None, str]:
    for e in entries:
        ets = float(e.get("ts", 0.0))
        if e.get("bot_id") == my_id:
            continue
        key = f"{e.get('bot_id')}:{ets}"
        if key in handled_keys:
            continue
        age_s = now_wall - ets
        if age_s > 120.0 or age_s < -30.0:
            continue
        epos = e.get("pos") or []
        if epos and len(epos) >= 3 and pos != (0.0, 0.0, 0.0):
            dx = float(epos[0]) - pos[0]
            dz = float(epos[2]) - pos[2]
            if (dx * dx + dz * dz) ** 0.5 > 90.0:
                continue
        to_id = str(e.get("to_id", ""))
        if to_id == my_id and directed_ok:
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
    def __init__(self, bot_id: str, name: str, settings: Any, index: int) -> None:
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
        self.social_meta: dict[str, str] = {}
        self.social_queued_at = 0.0
        self.seq = random.randint(1, 500_000_000)
        self.status: dict[str, Any] = {}

    def next_seq(self) -> int:
        self.seq = (self.seq % 2_000_000_000) + 1
        return self.seq


class BotAdminServer:
    def __init__(self, port: int, status_fn, feed: SocialFeed, agents_getter) -> None:
        self.port = port
        self.status_fn = status_fn
        self.feed = feed
        self.agents_getter = agents_getter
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
        self.admin = BotAdminServer(
            settings.bots_admin_port,
            self.build_status,
            self.feed,
            lambda: self.agents,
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
        return {
            "ts": round(time.time(), 3),
            "count": len(bots),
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
                    self.agents[bid] = BotAgent(bid, name, self.settings, i)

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

    def _queue_action(self, ag: BotAgent, action: dict[str, Any]) -> None:
        w = command_to_wire(str(action.get("action", "stop")), action.get("params") or {})
        self._pending[ag.bot_id] = (ag.next_seq(), time.monotonic(), w)

    def _tick_agent_policy(self, ag: BotAgent, gs: GameState) -> str:
        wname, _wx, _wz, wbearing, wdist = ag.waypoints.target_for(gs.position)
        wp = (wbearing, wdist, wname)
        dec = ag.policy.step(gs, speaking=False, waypoint=wp)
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
            }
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

    def _tick_social_for_agent(self, ag: BotAgent, gs: GameState) -> None:
        now_m = time.monotonic()
        self._social_tokens = min(
            2.0,
            self._social_tokens
            + (now_m - self._social_last_refill) * float(self.settings.bots_social_rate_per_s),
        )
        self._social_last_refill = now_m

        if ag.social_future is not None:
            if ag.social_future.done():
                fut = ag.social_future
                meta = ag.social_meta
                ag.social_future = None
                ag.social_meta = {}
                try:
                    text = clean_reply(fut.result())
                except Exception as exc:
                    log.debug("bot %s social LLM failed: %s", ag.bot_id, exc)
                    return
                self.feed.post(
                    ag.bot_id,
                    ag.name,
                    text,
                    to_id=meta.get("to_id", ""),
                    to_name=meta.get("to_name", ""),
                    pos=list(gs.position),
                )
                ag.last_said = text
                ag.last_social_ts = time.monotonic()
            return

        cooldown_ok = time.monotonic() - ag.last_social_ts > ag.next_social_interval
        directed_ok = time.monotonic() - ag.last_social_ts > 14.0
        cand, key = select_social_candidate(
            self.feed.snapshot(limit=120),
            ag.bot_id,
            gs.position,
            ag.handled_social_keys,
            cooldown_ok,
            directed_ok,
            time.time(),
        )

        context_user = ""
        meta: dict[str, str] = {"to_id": "", "to_name": ""}
        if cand is not None and key:
            sender = str(cand.get("bot_name", "survivor"))
            meta = {"to_id": str(cand.get("bot_id", "")), "to_name": sender}
            sit = (
                f"Your health is {gs.health:.0f}, holding {gs.hands_item or 'nothing'}, "
                f"carrying {', '.join(gs.inventory[:6]) or 'nothing extra'}."
            )
            context_user = f"{sit}\n{sender} said nearby: {cand.get('text', '')!r}"
        elif cooldown_ok:
            players = [
                (d, s) for d, s in parse_nearby_players(list(gs.nearby_targets or [])) if d <= 38.0
            ]
            if players:
                dist, _ = players[0]
                pname = self._guess_peer_name(ag.bot_id, gs.position, dist)
                sit = (
                    f"Your health is {gs.health:.0f}, holding {gs.hands_item or 'nothing'}, "
                    f"carrying {', '.join(gs.inventory[:6]) or 'nothing extra'}."
                )
                context_user = (
                    f"{sit}\nYou spot {pname} about {dist:.0f} meters away. "
                    "Greet them briefly or offer to trade supplies."
                )
        else:
            return


        max_inflight = int(self.settings.bots_social_max_inflight)
        if cand is not None and key and str(cand.get("to_id", "")) == ag.bot_id:
            if len(self._social_futures) >= max_inflight * 2:
                return
        elif self._social_tokens < 1.0 or len(self._social_futures) >= max_inflight:
            return

        if context_user:
            ag.handled_social_keys.add(key)
            if len(ag.handled_social_keys) > 500:
                ag.handled_social_keys = set(list(ag.handled_social_keys)[-250:])
            ag.next_social_interval = self.settings.bots_social_cooldown_s + random.uniform(0, 20)
            self._social_tokens = max(0.0, self._social_tokens - 1.0)
            ag.social_future = self.exec_pool.submit(
                self.planner._call, ag.social_system, context_user, 85
            )
            ag.social_meta = meta
            ag.social_queued_at = now_m

    def run(self) -> None:
        self.admin.start()
        loop_s = max(0.4, float(self.settings.bots_loop_s))
        try:
            while self._running:
                t0 = time.monotonic()
                batch = self._read_batch_state()
                self._update_sim_telemetry(batch)
                parsed = parse_batch_agents(batch) if batch else []
                self._sync_agents(parsed)

                # Ack pending commands from server lastSeq telemetry.
                now_m = time.monotonic()
                for p in parsed:
                    ag = self.agents.get(p["id"])
                    if ag is None:
                        continue
                    gs: GameState = p["gs"]
                    pend = self._pending.get(ag.bot_id)
                    if pend is not None and (gs.last_seq >= pend[0] or now_m - pend[1] > 20.0):
                        self._pending.pop(ag.bot_id, None)

                    if not gs.connected or gs.health <= 0:
                        mode = "waiting_respawn_or_boot"
                    else:
                        mode = self._tick_agent_policy(ag, gs)
                    ag.mode = mode
                    ag.status = {
                        "bot_id": ag.bot_id,
                        "name": ag.name,
                        "ts": round(time.time(), 3),
                        "connected": gs.connected,
                        "health": round(gs.health, 1),
                        "blood": round(gs.blood, 0),
                        "energy": round(gs.energy, 1),
                        "water": round(gs.water, 1),
                        "position": [round(v, 1) for v in gs.position],
                        "hands_item": gs.hands_item,
                        "zombies_killed": gs.zombies_killed,
                        "nearby_targets": list(gs.nearby_targets or [])[:8],
                        "last_action_result": gs.last_action_result,
                        "last_said": ag.last_said,
                        "mode": mode,
                    }
                    if gs.connected and gs.health > 0:
                        self._tick_social_for_agent(ag, gs)

                write_json_atomic(self.batch_cmd_path, build_batch_cmd(self._pending))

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
