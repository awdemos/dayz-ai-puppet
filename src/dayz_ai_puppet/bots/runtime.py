"""Multi-bot controller: runs independent survival and social policies per server-side bot."""

from __future__ import annotations

import concurrent.futures
import json
import logging
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from dayz_ai_puppet.live.bridge import ServerBridge
from dayz_ai_puppet.live.planner import LivePlanner
from dayz_ai_puppet.live.policy import SurvivalPolicy, WaypointDirector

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
    import re

    out: list[tuple[float, str]] = []
    for s in targets or []:
        m = re.match(r"^Player\s*\((\d+(?:\.\d+)?)m\s+[A-Z]{1,2}\)$", str(s).strip())
        if m:
            out.append((float(m.group(1)), str(s).strip()))
    return sorted(out, key=lambda t: t[0])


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
            self._entries = self._entries[-300:]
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


class BotWorker:
    def __init__(
        self,
        bot_id: str,
        name: str,
        base_dir: Path,
        settings: Any,
        feed: SocialFeed,
        index: int = 0,
        peers_getter: Any = None,
    ) -> None:
        self.bot_id = bot_id
        self.name = name
        self.settings = settings
        self.feed = feed
        self.peers_getter = peers_getter or (lambda: [])
        self.index = index
        self.base_dir = base_dir
        bot_dir = base_dir / bot_id
        bot_dir.mkdir(parents=True, exist_ok=True)
        self.bridge = ServerBridge(
            str(bot_dir / "command.json"),
            str(bot_dir / "state.json"),
            max_state_age_s=12.0,
        )
        self.policy = SurvivalPolicy(
            settings.bots_llm_min_interval_s + (index * 1.7)
        )
        eo = self.policy._escape_offsets
        k = index % len(eo)
        self.policy._escape_offsets = eo[k:] + eo[:k]
        self.waypoints = WaypointDirector(rank_offset=index % 3)
        self.planner = LivePlanner(
            settings, persona=name, persona_style=PERSONAS.get(name, "Friendly survivor.")
        )
        self.exec_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=2, thread_name_prefix=f"bot-{bot_id}"
        )
        self._llm_future: concurrent.futures.Future | None = None
        self._social_future: concurrent.futures.Future | None = None
        self._social_queued_meta: dict[str, Any] = {}
        self._last_social_ts = 0.0
        self._handled_social_keys: set[str] = set()
        self._next_social_interval = settings.bots_social_cooldown_s + index * 7.0
        self._last_pos: tuple[float, ...] | None = None
        self.mode = "starting"
        self.last_said = ""
        self.last_reason = ""
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.status: dict[str, Any] = {}
        self._audit_path = bot_dir / "audit.jsonl"

    def start(self) -> None:
        self.thread = threading.Thread(
            target=self._run_safe, daemon=True, name=f"bot-{self.bot_id}"
        )
        self.thread.start()

    def _audit(self, rec: dict[str, Any]) -> None:
        try:
            with self._audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _run_safe(self) -> None:
        try:
            self._run()
        except Exception as exc:
            log.exception("Bot worker %s crashed", self.bot_id)
            self.mode = f"error:{type(exc).__name__}"

    def _run(self) -> None:
        while not self.stop_event.is_set():
            t0 = time.monotonic()
            try:
                self._tick()
            except Exception as exc:
                log.warning("Bot %s tick error: %s", self.bot_id, exc)
            elapsed = time.monotonic() - t0
            self.stop_event.wait(max(0.4, self.settings.live_tick_s - elapsed))

    def _tick(self) -> None:
        gs = self.bridge.get_state()
        now = time.monotonic()
        st: dict[str, Any] = {
            "bot_id": self.bot_id,
            "name": self.name,
            "ts": round(time.time(), 3),
            "connected": bool(gs.connected),
            "health": round(float(gs.health), 1),
            "blood": round(float(gs.blood), 0),
            "energy": round(float(gs.energy), 1),
            "water": round(float(gs.water), 1),
            "position": [round(float(v), 1) for v in gs.position],
            "hands_item": gs.hands_item,
            "inventory": list(gs.inventory[:14]),
            "zombies_killed": gs.zombies_killed,
            "nearby_targets": list(getattr(gs, "nearby_targets", None) or [])[:8],
            "nearby_items": list(gs.nearby_items or [])[:8],
            "last_action_result": gs.last_action_result,
            "last_said": self.last_said,
        }

        if not gs.connected or gs.health <= 0:
            st["mode"] = "dead_or_disconnected_waiting_server_respawn"
            self.status = st
            self.stop_event.wait(1.0)
            return

        wname, _wx, _wz, wbearing, wdist = self.waypoints.target_for(gs.position)
        wp = (wbearing, wdist, wname)

        dec = self.policy.step(gs, speaking=False, waypoint=wp)
        self.last_reason = dec.reason
        mode = f"policy:{dec.reason}"
        if dec.ask_llm and self._llm_future is None:
            extra = {
                "waypoint_name": wname,
                "waypoint_distance_m": round(wdist, 0),
                "waypoint_bearing_deg": round(wbearing, 0),
            }
            self._llm_future = self.exec_pool.submit(
                self.planner.decide, gs, extra=extra, lessons=[]
            )

        policy_action = dec.action is not None
        if policy_action:
            self.bridge.apply_dict(dec.action)
            self._audit({"ts": round(time.time(), 3), "src": "policy", "action": dec.action})

        if self._llm_future is not None and self._llm_future.done():
            fut = self._llm_future
            self._llm_future = None
            try:
                act = fut.result()
            except Exception as exc:
                log.debug("bot %s planner failed: %s", self.bot_id, exc)
                act = {}
            if isinstance(act, dict) and act.get("action"):
                is_move = act.get("action") == "move"
                if is_move and "heading_bearing" not in (act.get("params") or {}):
                    act.setdefault("params", {})["heading_bearing"] = round(wbearing, 1)
                if not ((is_move or act.get("action") == "loot") and policy_action):
                    self.bridge.apply_dict(act)
                    self._audit({"ts": round(time.time(), 3), "src": "llm", "action": act})
                    mode = f"llm:{act.get('action')}"

        self._tick_social(gs, now)

        st["mode"] = mode
        st["last_said"] = self.last_said
        self.status = st

    def _tick_social(self, gs: Any, now: float) -> None:
        if self._social_future is not None:
            if self._social_future.done():
                fut = self._social_future
                meta = self._social_queued_meta
                self._social_future = None
                self._social_queued_meta = {}
                try:
                    text = fut.result()
                except Exception as exc:
                    log.debug("bot %s social llm failed: %s", self.bot_id, exc)
                    return
                if text and not self.stop_event.is_set():
                    self.last_said = text
                    self.feed.post(
                        self.bot_id,
                        self.name,
                        text,
                        to_id=str(meta.get("to_id", "")),
                        to_name=str(meta.get("to_name", "")),
                        pos=list(gs.position),
                    )
                    self._last_social_ts = time.monotonic()
            return

        entries = self.feed.snapshot(limit=40)
        reply_target: dict[str, Any] | None = None
        cooldown_ok = now - self._last_social_ts > self._next_social_interval
        for e in entries:
            ets = float(e.get("ts", 0.0))
            if e.get("bot_id") == self.bot_id:
                continue
            key = f"{e.get('bot_id')}:{ets}"
            if key in self._handled_social_keys:
                continue
            to_id = str(e.get("to_id", ""))
            age_s = time.time() - ets
            if age_s > 90.0:
                continue
            epos = e.get("pos") or []
            if epos and len(epos) >= 3 and gs.position != (0.0, 0.0, 0.0):
                dx = float(epos[0]) - gs.position[0]
                dz = float(epos[2]) - gs.position[2]
                dist_m = (dx * dx + dz * dz) ** 0.5
                if dist_m > 85.0:
                    continue
            if to_id == self.bot_id:
                if now - self._last_social_ts > 10.0:
                    reply_target = e
                    self._handled_social_keys.add(key)
                    break
            elif to_id == "" and cooldown_ok:
                already_answered = any(
                    float(o.get("ts", 0)) > ets
                    and str(o.get("to_id", "")) == str(e.get("bot_id", ""))
                    for o in entries
                )
                if not already_answered:
                    reply_target = e
                    self._handled_social_keys.add(key)
                    break
        if len(self._handled_social_keys) > 400:
            self._handled_social_keys = set(list(self._handled_social_keys)[-200:])
        context_note = ""
        heard_text: str | None = None
        to_id = ""
        to_name = ""

        if reply_target is not None and (
            cooldown_ok
            or (str(reply_target.get("to_id")) == self.bot_id and now - self._last_social_ts > 12.0)
        ):
            sender = str(reply_target.get("bot_name", "survivor"))
            to_id = str(reply_target.get("bot_id", ""))
            to_name = sender
            heard_text = str(reply_target.get("text", ""))
            context_note = f"Reply directly to {sender} (a nearby survivor)."
        elif cooldown_ok:
            players = parse_nearby_players(list(getattr(gs, "nearby_targets", None) or []))
            players = [(d, s) for d, s in players if d <= 40.0]
            if players:
                dist, _raw = players[0]
                target_name = self._guess_nearest_peer_name(gs.position, dist)
                context_note = (
                    f"You notice another survivor ({target_name}) about {dist:.0f} meters away. "
                    "Greet them naturally, say what you are looking for, or offer to trade."
                )

        if context_note and self._social_future is None:
            self._next_social_interval = (
                self.settings.bots_social_cooldown_s + random.uniform(0, 18)
            )
            self._social_queued_meta = {"to_id": to_id, "to_name": to_name}
            self._social_future = self.exec_pool.submit(
                self.planner.reply_speech, heard_text, gs, context_note
            )

    def _guess_nearest_peer_name(self, pos: tuple[float, ...], reported_dist: float) -> str:
        try:
            peers = self.peers_getter(self.bot_id, pos)
            best_name = "another survivor"
            best_err = 999.0
            for name, ppos in peers:
                dx = ppos[0] - pos[0]
                dz = ppos[2] - pos[2]
                actual_d = (dx * dx + dz * dz) ** 0.5
                err = abs(actual_d - reported_dist)
                if err < best_err and err < 6.0:
                    best_err = err
                    best_name = name
            return best_name
        except Exception:
            return "another survivor"

    def close(self) -> None:
        self.stop_event.set()
        self.exec_pool.shutdown(wait=False, cancel_futures=True)
        self.bridge.close()


class BotAdminServer:
    def __init__(self, port: int, status_fn, social_feed: SocialFeed, workers_getter) -> None:
        self.port = port
        self.status_fn = status_fn
        self.feed = social_feed
        self.workers_getter = workers_getter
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
                    workers = outer.workers_getter()
                    target = None
                    for w in workers.values():
                        if w.bot_id == key or w.name.lower() == key.lower():
                            target = w
                            break
                    if target is None:
                        self._json(404, {"ok": False, "error": f"bot not found: {key}"})
                        return
                    if not text:
                        self._json(400, {"ok": False, "error": "text required"})
                        return
                    rec = outer.feed.post(
                        target.bot_id,
                        target.name,
                        text[:220],
                        pos=list(target.status.get("position", [])),
                    )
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
        self.manifest_path = Path(settings.bots_manifest_file)
        self.feed = SocialFeed(self.base_dir / "social.jsonl")
        self.workers: dict[str, BotWorker] = {}
        self._lock = threading.Lock()
        self._running = True
        self.admin = BotAdminServer(
            settings.bots_admin_port,
            self.build_status,
            self.feed,
            lambda: dict(self.workers),
        )

    def peer_positions(
        self, exclude_id: str, pos: tuple[float, ...]
    ) -> list[tuple[str, tuple[float, ...]]]:
        with self._lock:
            out: list[tuple[str, tuple[float, ...]]] = []
            for bid, w in self.workers.items():
                if bid == exclude_id or not (w.status or {}).get("connected"):
                    continue
                p = (w.status or {}).get("position") or []
                if len(p) >= 3:
                    out.append((w.name, (float(p[0]), float(p[1]), float(p[2]))))
            return out

    def build_status(self) -> dict[str, Any]:
        with self._lock:
            bots = {}
            for bid, w in self.workers.items():
                bots[bid] = w.status or {"bot_id": bid, "name": w.name, "mode": w.mode}
        return {
            "ts": round(time.time(), 3),
            "count": len(bots),
            "bots": bots,
            "social": self.feed.snapshot(limit=30),
        }

    def sync_workers(self) -> None:
        desired = load_manifest(self.manifest_path)
        desired_ids = {bid for bid, _ in desired}
        with self._lock:
            for bid in list(self.workers.keys()):
                if bid not in desired_ids:
                    log.info("Stopping removed bot worker %s", bid)
                    self.workers.pop(bid).close()
            for idx, (bid, name) in enumerate(desired):
                if bid not in self.workers:
                    log.info("Starting bot worker %s (%s)", bid, name)
                    self.workers[bid] = BotWorker(
                        bid,
                        name,
                        self.base_dir,
                        self.settings,
                        self.feed,
                        index=idx,
                        peers_getter=self.peer_positions,
                    )
                    self.workers[bid].start()

    def run(self) -> None:
        self.admin.start()
        try:
            while self._running:
                self.sync_workers()
                time.sleep(5.0)
        finally:
            self.stop()

    def stop(self) -> None:
        self._running = False
        self.admin.stop()
        with self._lock:
            for w in list(self.workers.values()):
                w.close()
            self.workers.clear()
