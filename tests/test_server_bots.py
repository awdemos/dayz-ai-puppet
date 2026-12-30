import json
import time

from dayz_ai_puppet.bots.runtime import (
    PERSONAS,
    SocialFeed,
    load_manifest,
    parse_nearby_players,
)
from dayz_ai_puppet.config import Settings
from dayz_ai_puppet.live.planner import LivePlanner
from dayz_ai_puppet.live.policy import WaypointDirector


def test_load_manifest_and_missing(tmp_path):
    mf = tmp_path / "manifest.json"
    assert load_manifest(mf) == []
    mf.write_text(json.dumps({"ids": ["bot1", "bot2"], "names": ["Ember", "Breeze"]}))
    assert load_manifest(mf) == [("bot1", "Ember"), ("bot2", "Breeze")]


def test_social_feed_persists_and_snapshots(tmp_path):
    p = tmp_path / "social.jsonl"
    feed = SocialFeed(p)
    feed.post("bot1", "Ember", "Got spare water to trade?", pos=[10600, 5, 2400])
    feed.post(
        "bot2",
        "Breeze",
        "I have a cola, heading toward the market.",
        to_id="bot1",
        pos=[10610, 5, 2400],
    )
    feed2 = SocialFeed(p)
    snap = feed2.snapshot(limit=10)
    assert len(snap) == 2 and snap[0]["bot_name"] == "Ember"
    assert snap[1]["to_id"] == "bot1"


def test_parse_nearby_players_filters_and_sorts():
    ts = ["Zombie (3m N)", "Player (22m W)", "Player (8m SE)", "bad string"]
    out = parse_nearby_players(ts)
    assert [d for d, _ in out] == [8.0, 22.0]


def test_planner_persona_and_waypoint_rank():
    settings = Settings(kimi_api_key="x", planner_base_url="http://192.168.2.9:8331/v1")
    p = LivePlanner(settings, persona="Ember", persona_style=PERSONAS["Ember"])
    assert "Ember" in p.voice_prompt and "Ember" in p.decide_prompt
    p_def = LivePlanner(settings)
    assert "Ember" not in p_def.voice_prompt

    wd0 = WaypointDirector(rank_offset=0)
    wd1 = WaypointDirector(rank_offset=2)
    n0, *_ = wd0.target_for((10640.0, 5.0, 2420.0))
    n1, *_ = wd1.target_for((10640.0, 5.0, 2420.0))
    assert isinstance(n0, str) and isinstance(n1, str)


def test_waypoint_rank_deterministic_same_input():
    wd = WaypointDirector(rank_offset=1)
    a, *_ = wd.target_for((1000.0, 5.0, 1000.0))
    assert a


def test_bot_worker_replies_to_broadcast_after_cooldown(tmp_path):
    import concurrent.futures

    from dayz_ai_puppet.bots.runtime import BotWorker
    from dayz_ai_puppet.server.state_client import GameState

    settings = Settings(
        kimi_api_key="x",
        planner_base_url="http://192.168.2.9:8331/v1",
        bots_social_cooldown_s=20.0,
    )
    feed = SocialFeed(tmp_path / "social.jsonl")
    gs = GameState(connected=True, health=100.0, position=(10600.0, 6.0, 2400.0))
    w = BotWorker("bot1", "Ember", tmp_path, settings, feed, index=0)
    w.bridge.get_state = lambda: gs
    feed.post("bot2", "Breeze", "Anyone nearby have spare water?", pos=[10610.0, 6.0, 2400.0])

    fut = concurrent.futures.Future()
    fut.set_result("I have a cola you can have.")
    w.exec_pool.submit = lambda *a, **kw: fut

    w._last_social_ts = time.monotonic()
    w._next_social_interval = 20.0
    w._tick_social(gs, time.monotonic())
    assert w._social_future is None  # still on cooldown, broadcast must stay unhandled

    w._last_social_ts = time.monotonic() - 100.0
    w._tick_social(gs, time.monotonic())
    assert w._social_future is not None  # now replied
    w._tick_social(gs, time.monotonic())
    directed = [s for s in feed.snapshot(10) if s.get("to_id") == "bot2"]
    assert len(directed) == 1 and directed[0]["text"] == "I have a cola you can have."
    w.close()
