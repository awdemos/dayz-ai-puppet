#!/usr/bin/env python3
"""Staged server-side bot load tester.

Scales $profile:DayZAIPuppet/bots.json through stages (for example 10,25,50), samples
the batched controller admin endpoint, and reports server simulation rate, bot movement,
command delivery lag, LLM pool throughput/latency/failover, and social output.
"""

from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path
from urllib.request import urlopen

BOTS_JSON = Path("/var/home/a/dayz-server/profiles/DayZAIPuppet/bots.json")
BOTS_API = "http://127.0.0.1:8766/status"
FROST_API = "http://127.0.0.1:8765/status"


def fetch_json(url: str, timeout: float = 5.0) -> dict:
    try:
        with urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return {}


def set_bot_count(count: int) -> dict:
    cfg = json.loads(BOTS_JSON.read_text(encoding="utf-8"))
    cfg["enabled"] = count > 0
    cfg["count"] = count
    tmp = BOTS_JSON.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    tmp.replace(BOTS_JSON)
    return cfg


def run_stage(count: int, duration_s: float, warmup_s: float = 20.0) -> dict:
    set_bot_count(count)
    print(f"[stage {count}] scaling to {count} bots, warmup {warmup_s:.0f}s...", flush=True)
    time.sleep(warmup_s)

    samples = []
    positions: dict[str, list[tuple[float, float]]] = {}
    start_positions: dict[str, tuple[float, float]] = {}
    t_start = time.time()
    while time.time() - t_start < duration_s:
        st = fetch_json(BOTS_API)
        frost = fetch_json(FROST_API)
        if st:
            st["_frost_connected"] = bool(frost.get("connected"))
            st["_frost_pos"] = frost.get("position")
            samples.append(st)
            for bid, b in (st.get("bots") or {}).items():
                p = b.get("position") or []
                if len(p) >= 3 and b.get("connected"):
                    xy = (float(p[0]), float(p[2]))
                    positions.setdefault(bid, []).append(xy)
                    start_positions.setdefault(bid, xy)
        time.sleep(5.0)

    # Read final batch state for lastSeq ack check.
    batch_path = BOTS_JSON.parent / "bots" / "bots_state.json"
    cmd_path = BOTS_JSON.parent / "bots" / "bots_cmd.json"
    batch = json.loads(batch_path.read_text()) if batch_path.exists() else {}
    cmd = json.loads(cmd_path.read_text()) if cmd_path.exists() else {}
    cmd_seqs = {bid: sq for bid, sq in zip(cmd.get("ids", []), cmd.get("seqs", []), strict=False)}
    pending_unacked = sum(
        1
        for bid, lseq in zip(batch.get("ids", []), batch.get("lastSeq", []), strict=False)
        if bid in cmd_seqs and cmd_seqs[bid] > lseq
    )

    sim_rates = [
        s["sim_rate"]
        for s in samples
        if s.get("sim_rate") is not None and 0.0 < s["sim_rate"] < 3.0
    ]
    ticks_ps = [
        s["server_move_ticks_per_s"]
        for s in samples
        if s.get("server_move_ticks_per_s") is not None and s["server_move_ticks_per_s"] > 0.0
    ]
    frost_ok = sum(1 for s in samples if s.get("_frost_connected"))
    moving_bots = 0
    move_dists = []
    for bid, pts in positions.items():
        if len(pts) < 2:
            continue
        total = 0.0
        for a, b in zip(pts, pts[1:], strict=False):
            total += math.hypot(b[0] - a[0], b[1] - a[1])
        move_dists.append(round(total, 1))
        if total >= 20.0:
            moving_bots += 1

    social_lines = 0
    directed = 0
    if samples:
        seen_ts = set()
        for s in samples:
            for e in s.get("social", []):
                key = (e.get("bot_id"), e.get("ts"))
                if key not in seen_ts and e.get("ts", 0) >= t_start - 5:
                    seen_ts.add(key)
                    social_lines += 1
                    if e.get("to_id"):
                        directed += 1

    last_pool = samples[-1]["llm_pool"] if samples and "llm_pool" in samples[-1] else {}
    first_pool = samples[0]["llm_pool"] if samples else {}
    pool_delta = {}
    for url, vals in last_pool.items():
        f = first_pool.get(url, {})
        calls_d = vals.get("calls", 0) - f.get("calls", 0)
        ok_d = vals.get("ok", 0) - f.get("ok", 0)
        fail_d = vals.get("fail", 0) - f.get("fail", 0)
        pool_delta[url] = {
            "calls_delta": calls_d,
            "ok_delta": ok_d,
            "fail_delta": fail_d,
            "avg_ok_ms_end": vals.get("avg_ok_ms"),
        }

    summary = {
        "target_bots": count,
        "duration_s": round(duration_s, 1),
        "reported_bots_last": samples[-1]["count"] if samples else 0,
        "pending_unacked_end": pending_unacked,
        "samples": len(samples),
        "sim_rate_mean": round(sum(sim_rates) / max(1, len(sim_rates)), 4),
        "sim_rate_min": round(min(sim_rates), 4) if sim_rates else None,
        "move_ticks_per_s_mean": round(sum(ticks_ps) / max(1, len(ticks_ps)), 3),
        "bots_moving_over_20m": moving_bots,
        "bots_with_motion_data": len(move_dists),
        "bot_path_median_m": sorted(move_dists)[len(move_dists) // 2] if move_dists else 0,
        "social_lines_new": social_lines,
        "directed_lines_new": directed,
        "frost_connected_pct": round(100.0 * frost_ok / max(1, len(samples)), 1),
        "llm_pool_delta": pool_delta,
    }
    print(f"[stage {count}] SUMMARY: {json.dumps(summary)}", flush=True)
    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stages", default="10,25,50")
    ap.add_argument("--duration", type=float, default=180.0)
    ap.add_argument("--warmup", type=float, default=20.0)
    ap.add_argument("--leave-count", type=int, default=-1)
    ap.add_argument("--out", default="/tmp/bot-load-test-summary.json")
    args = ap.parse_args()

    results = []
    for part in args.stages.split(","):
        n = int(part.strip())
        if n > 0:
            results.append(run_stage(n, args.duration, args.warmup))
    if args.leave_count >= 0:
        set_bot_count(args.leave_count)
    Path(args.out).write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"Done. Summary written to {args.out}", flush=True)


if __name__ == "__main__":
    main()
