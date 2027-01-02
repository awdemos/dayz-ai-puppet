import json
import time
from unittest.mock import MagicMock

from dayz_ai_puppet.bots.runtime import (
    BotSupervisor,
    SocialFeed,
    build_batch_cmd,
    command_to_wire,
    load_exclude_ids,
    load_manifest,
    parse_batch_agents,
    parse_nearby_players,
    resolve_mentioned_bot,
    select_social_candidate,
)
from dayz_ai_puppet.config import Settings
from dayz_ai_puppet.live.planner import LivePlanner
from dayz_ai_puppet.live.policy import WaypointDirector
from dayz_ai_puppet.server.state_client import GameState


def _settings(**kw) -> Settings:
    base = {"kimi_api_key": "x", "planner_base_url": "http://192.168.2.9:8331/v1"}
    base.update(kw)
    return Settings(**base)


def test_load_manifest_and_missing(tmp_path):
    mf = tmp_path / "manifest.json"
    assert load_manifest(mf) == []
    mf.write_text(json.dumps({"ids": ["bot1", "bot2"], "names": ["Ember", "Breeze"]}))
    assert load_manifest(mf) == [("bot1", "Ember"), ("bot2", "Breeze")]


def test_load_exclude_ids(tmp_path):
    ex = tmp_path / "exclude.json"
    assert load_exclude_ids(ex) == set()
    ex.write_text(json.dumps({"ids": ["bot2", " bot3 ", ""]}))
    assert load_exclude_ids(ex) == {"bot2", "bot3"}
    ex.write_text(json.dumps(["bot5"]))
    assert load_exclude_ids(ex) == {"bot5"}
    ex.write_text("not json")
    assert load_exclude_ids(ex) == set()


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
    settings = _settings()
    p = LivePlanner(settings, persona="Ember", persona_style="bold")
    assert "Ember" in p.voice_prompt and "Ember" in p.decide_prompt
    p_def = LivePlanner(settings)
    assert "Ember" not in p_def.voice_prompt

    wd0 = WaypointDirector(rank_offset=0)
    wd1 = WaypointDirector(rank_offset=2)
    assert isinstance(wd0.target_for((10640.0, 5.0, 2420.0))[0], str)
    assert isinstance(wd1.target_for((10640.0, 5.0, 2420.0))[0], str)


def test_batch_state_parse_and_command_wire(tmp_path):
    batch = {
        "ids": ["bot1", "bot2"],
        "names": ["Ember", "Breeze"],
        "connected": [1, 0],
        "health": [99.5, 0.0],
        "blood": [4900.0, 0.0],
        "energy": [400.0, 0.0],
        "water": [500.0, 0.0],
        "posX": [10600.2, 0.0],
        "posY": [6.1, 0.0],
        "posZ": [2401.7, 0.0],
        "moveRemaining": [3.5, 0.0],
        "zombiesKilled": [1, 0],
        "lastSeq": [44, 0],
        "trackedAlive": [1, 0],
        "trackedDist": [6.5, -1.0],
        "recentDamage": [0.5, 0.0],
        "handsItem": ["KitchenKnife", ""],
        "stance": ["stand", "stand"],
        "lastResult": ["looted Pear", ""],
        "nearbyTargets": ["Zombie (4m NE)|Player (12m W)", ""],
        "nearbyItems": ["Pear (5m N)", ""],
        "inventory": ["KitchenKnife,Pear,BandageDressing", ""],
    }
    parsed = parse_batch_agents(batch)
    assert len(parsed) == 2
    gs = parsed[0]["gs"]
    assert gs.connected and gs.health == 99.5 and gs.position == (10600.2, 6.1, 2401.7)
    assert gs.nearby_targets == ["Zombie (4m NE)", "Player (12m W)"]
    assert gs.inventory == ["KitchenKnife", "Pear", "BandageDressing"]
    assert parsed[1]["gs"].connected is False

    w_move = command_to_wire("move", {"forward": 1.0, "duration": 4.0, "heading_bearing": 90.0})
    assert w_move["distance"] == 20.0 and w_move["heading_bearing"] == 90.0
    w_look = command_to_wire("look", {"yaw": -45})
    assert w_look["action"] == "move" and w_look["yaw_delta"] == -45.0

    pend = {"bot1": (77, 0.0, w_move)}
    payload = build_batch_cmd(pend)
    assert payload["ids"] == ["bot1"] and payload["seqs"] == [77]
    assert payload["distances"] == [20.0] and payload["headingBearings"] == [90.0]


def test_select_social_candidate_keeps_unanswered_broadcast_until_cooldown():
    now_wall = 1000.0
    entries = [
        {
            "ts": 990.0,
            "bot_id": "bot2",
            "bot_name": "Breeze",
            "text": "Got water?",
            "to_id": "",
            "pos": [0, 0, 0],
        }
    ]
    handled: set[str] = set()
    c1, k1 = select_social_candidate(entries, "bot1", (0, 0, 0), handled, False, False, now_wall)
    assert c1 is None and k1 == "" and not handled
    c2, k2 = select_social_candidate(entries, "bot1", (0, 0, 0), handled, True, False, now_wall)
    assert c2 is not None and k2 and k2 not in handled
    handled.add(k2)
    c3, _ = select_social_candidate(entries, "bot1", (0, 0, 0), handled, True, False, now_wall)
    assert c3 is None


def test_live_planner_multi_pool_failover_and_round_robin(monkeypatch):
    monkeypatch.setattr(
        "dayz_ai_puppet.live.planner.OpenAI",
        MagicMock(return_value=MagicMock()),
    )
    settings = _settings(
        planner_extra_base_urls="http://192.168.2.4:8320/v1",
        bots_llm_timeout_s=5.0,
    )
    p = LivePlanner(settings, compact=True)
    good_client = MagicMock()
    ok_resp = MagicMock()
    ok_resp.choices = [MagicMock()]
    ok_resp.choices[0].message.content = '{"action":"stop"}'
    good_client.chat.completions.create.return_value = ok_resp

    bad_client = MagicMock()
    bad_client.chat.completions.create.side_effect = TimeoutError("boom")

    p._extra_endpoints = [
        ("http://pool-b/v1", bad_client, "model-b"),
        ("http://pool-c/v1", good_client, "model-c"),
    ]
    bad_client2 = bad_client

    fail_client = MagicMock()
    fail_client.chat.completions.create.side_effect = RuntimeError("primary down")
    p.client = fail_client
    text = p._call("sys", "user", 50)
    assert text == '{"action":"stop"}'
    assert good_client.chat.completions.create.call_count >= 1
    assert p.endpoint_stats["http://pool-b/v1"]["fail"] >= 1
    assert p.endpoint_stats["http://pool-c/v1"]["ok"] >= 1

    # Round robin starts at different offset on subsequent call.
    good_client.chat.completions.create.reset_mock()
    bad_client2.chat.completions.create.reset_mock()
    p._call("sys", "user2", 50)
    called_any = (
        bad_client2.chat.completions.create.called or good_client.chat.completions.create.called
    )
    assert called_any


def test_bot_supervisor_reads_batch_and_writes_commands(tmp_path):
    settings = _settings(bots_base_dir=str(tmp_path), bots_admin_port=0)
    sup = BotSupervisor(settings)
    batch = {
        "ids": ["bot1"],
        "names": ["Ember"],
        "connected": [1],
        "health": [100.0],
        "blood": [5000.0],
        "energy": [600.0],
        "water": [600.0],
        "posX": [10600.0],
        "posY": [6.0],
        "posZ": [2400.0],
        "moveRemaining": [0.0],
        "zombiesKilled": [0],
        "lastSeq": [0],
        "trackedAlive": [0],
        "trackedDist": [-1.0],
        "recentDamage": [0.0],
        "handsItem": ["KitchenKnife"],
        "stance": ["stand"],
        "lastResult": "",
        "nearbyTargets": [""],
        "nearbyItems": ["Pear (5m N)"],
        "inventory": ["KitchenKnife,Pear"],
        "moveTicks": 40,
        "serverTimeMs": 10000.0,
    }
    import time as _t

    (tmp_path / "bots_state.json").write_text(json.dumps(batch))
    st = sup._read_batch_state()
    assert st["ids"] == ["bot1"]
    sup._update_sim_telemetry(st)
    sup._update_sim_telemetry({**st, "moveTicks": 80, "serverTimeMs": 10000.0 + 10000.0})
    st["ts"] = _t.time()
    sup._update_sim_telemetry(st)
    sup._sync_agents(parse_batch_agents(batch))
    assert "bot1" in sup.agents
    w = command_to_wire("loot", {"item": "Pear"})
    sup._pending["bot1"] = (5, _t.monotonic(), w)
    assert len(sup._pending) == 1
    sup.stop()


def test_planner_circuit_breaker_skips_failing_endpoint(monkeypatch):
    monkeypatch.setattr("dayz_ai_puppet.live.planner.OpenAI", MagicMock(return_value=MagicMock()))
    settings = _settings(planner_extra_base_urls="http://extra/v1", bots_llm_timeout_s=1.0)
    p = LivePlanner(settings)
    bad = MagicMock()
    bad.chat.completions.create.side_effect = TimeoutError("timeout")
    good = MagicMock()
    ok_resp = MagicMock()
    ok_resp.choices = [MagicMock()]
    ok_resp.choices[0].message.content = "ok"
    good.chat.completions.create.return_value = ok_resp
    p.client = bad
    p._extra_endpoints = [("http://extra/v1", good, "m")]
    # Force both endpoints bad on first calls to trip primary circuit.
    p._rr_idx = 0
    p._call("s", "u1", 10)
    assert p._fail_streak[p.settings.planner_base_url] >= 1
    # Second call starting on primary should trip open after 2 failures and fail over.
    p._rr_idx = 0
    p._call("s", "u2", 10)
    assert p._open_until.get(p.settings.planner_base_url, 0.0) > 0
    # Now primary is circuit open: third call must NOT call primary at all.
    p._rr_idx = 0
    p.client.chat.completions.create.reset_mock()
    p._call("s", "u3", 10)
    assert not p.client.chat.completions.create.called
    assert p.endpoint_stats["http://extra/v1"]["ok"] >= 2


def test_negotiation_book_persistence_and_pact_expiry(tmp_path):

    from dayz_ai_puppet.bots.negotiation import RelationshipBook

    t0 = time.time()
    p = tmp_path / "rels.json"
    b = RelationshipBook(p)
    b.add_trust("bot2", 25.0)
    b.form_pact("bot2", "alliance", t0, 600.0)
    b.record_turn("bot2", "Breeze", "We should stick together", t0)
    b.save()
    b2 = RelationshipBook(p)
    assert b2.active_pact("bot2", t0 + 100.0) == "alliance"
    assert b2.get("bot2").trust >= 35.0
    assert b2.active_pact("bot2", t0 + 9999.0) == ""
    assert "Breeze" in b2.history_text("bot2")


def test_negotiation_bot_proposal_ack_handshake_is_symmetric():
    from dayz_ai_puppet.bots.negotiation import RelationshipBook, evaluate_negotiation

    now = 2000.0
    book_a = RelationshipBook()
    book_b = RelationshipBook()
    # Initial trust 12 is below alliance threshold 18 for direct unsolicited request.
    init = evaluate_negotiation(
        book_a, "bot2", "Breeze", "", ["Pear", "Pear"], now, initiative=True
    )
    assert init["decision"] in ("propose_alliance", "propose_trade", "propose_non_aggression")
    # B receives alliance proposal directly with trust boosted to 20 -> accepts and forms pact on B.
    book_b.add_trust("bot1", 10.0)
    rb = evaluate_negotiation(
        book_b, "bot1", "Ember", "want to ally?", [], now, proposal_type="alliance"
    )
    assert rb["decision"] == "accept_alliance"
    assert rb["ack_type"] == "accept_alliance"
    assert book_b.active_pact("bot1", now) == "alliance"
    # A receives B's ack -> A forms the matching pact.
    ra = evaluate_negotiation(
        book_a, "bot2", "Breeze", "yes allies", [], now, ack_type=rb["ack_type"]
    )
    assert ra["decision"] == "confirmed_alliance"
    assert book_a.active_pact("bot2", now) == "alliance"
    assert not ra["proposal_type"] and not ra["ack_type"]  # handshake terminates


def test_negotiation_trade_selects_spare_item_and_human_alliance():
    from dayz_ai_puppet.bots.negotiation import RelationshipBook, evaluate_negotiation

    book = RelationshipBook()
    now = 3000.0
    inv = ["KitchenKnife", "SodaCan_Cola", "SodaCan_Cola", "BandageDressing"]
    # Bot proposal for trade accepted -> trade item chosen and drop flagged once on acceptor.
    r = evaluate_negotiation(book, "bot2", "Breeze", "trade?", inv, now, proposal_type="trade")
    assert r["decision"] == "accept_trade" and r["trade_item"] == "SodaCan_Cola"
    assert r["apply_pact_now"] is True and r["trade_item"]

    # Human asks for alliance with positive trust -> pact formed immediately with human tag.
    h = evaluate_negotiation(
        book,
        "human_123",
        "Survivor",
        "Hey, want to form an alliance and team up?",
        inv,
        now,
        is_human=True,
    )
    assert h["decision"] == "accept_alliance"
    assert book.active_pact("human_123", now) == "alliance"

    # Bot offer followed by human affirmative -> human accepts pending offer.
    book.get("human_9").pending_offer_type = "trade"
    h2 = evaluate_negotiation(book, "human_9", "Sam", "yes deal", inv, now, is_human=True)
    assert h2["decision"] == "accept_trade" and h2["trade_item"]


def test_pact_move_action_and_tagged_nearby_players():
    from dayz_ai_puppet.bots.negotiation import pact_move_action

    gs = GameState(connected=True, position=(1000.0, 6.0, 1000.0), move_remaining=0.0)
    far = (1000.0, 6.0, 1080.0)  # 80m due north (bearing 0)
    m = pact_move_action(gs, far)
    assert m["action"] == "move"
    assert abs(m["params"]["heading_bearing"] - 0.0) < 0.5 or m["params"]["heading_bearing"] > 359
    assert pact_move_action(gs, (1000.0, 6.0, 1008.0)) is None

    assert parse_nearby_players(["Player:bot2 (12m NE)", "Player (20m W)"]) == [
        (12.0, "bot2"),
        (20.0, "Player"),
    ]


def test_handshake_ack_prioritized_over_older_plain_chat():
    entries = [
        {"ts": 1000.0, "bot_id": "bot3", "text": "hello", "to_id": "bot1", "pos": []},
        {
            "ts": 1001.0,
            "bot_id": "bot2",
            "text": "yes",
            "to_id": "bot1",
            "pos": [],
            "ack_type": "accept_alliance",
        },
    ]
    c, _ = select_social_candidate(entries, "bot1", (0, 0, 0), set(), False, True, 1005.0)
    assert c is not None and c.get("ack_type") == "accept_alliance"


def test_human_message_prioritized_over_bot_proposals_and_chat():
    entries = [
        {
            "ts": 10.0,
            "bot_id": "bot2",
            "text": "ally?",
            "to_id": "bot1",
            "proposal_type": "alliance",
            "pos": [],
        },
        {"ts": 11.0, "bot_id": "bot3", "text": "hi", "to_id": "bot1", "pos": []},
        {
            "ts": 12.0,
            "bot_id": "human_77",
            "text": "Ember over here",
            "to_id": "",
            "pos": [0, 0, 0],
        },
    ]
    c, _ = select_social_candidate(
        entries, "bot1", (0, 0, 0), set(), False, False, 20.0, human_ok=True
    )
    assert c is not None and c["bot_id"] == "human_77"


def test_resolve_mentioned_bot_by_name():
    names = {"ember": "bot1", "breeze": "bot2"}
    assert resolve_mentioned_bot("Hey Ember can we trade?", names) == "bot1"
    assert resolve_mentioned_bot("hi everyone", names) == ""


def test_fuzzy_mentions_and_human_intent_survive_typos():
    from dayz_ai_puppet.bots.negotiation import classify_human_intent

    names = {"ember": "bot1", "breeze": "bot2"}
    assert resolve_mentioned_bot("Eberm an we trde food?", names) == "bot1"
    assert classify_human_intent("Eberm can we trde food?") == "trade"
    assert classify_human_intent("let us from an allaince") == "alliance"


def test_chat_seq_seed_is_high_to_avoid_server_high_watermark_collision():
    from dayz_ai_puppet.bots.runtime import BotAgent

    a1 = BotAgent("bot1", "Ember", _settings(), 0)
    a2 = BotAgent("bot1", "Ember", _settings(), 0)
    assert a1.chat_seq > 1_000_000 and a2.chat_seq > 1_000_000
    assert a1.next_seq() != a2.next_seq() or a1.chat_seq != a2.chat_seq


def test_poll_frost_bridge_ingests_new_voice_lines_once(tmp_path, monkeypatch):
    settings = _settings(bots_base_dir=str(tmp_path / "bots"), bots_admin_port=0)
    sup = BotSupervisor(settings)
    # Parent dir holds fake Frost main state.json
    parent = (tmp_path / "bots").parent
    parent.mkdir(parents=True, exist_ok=True)
    (parent / "state.json").write_text(
        json.dumps({"connected": 1, "position": [100.0, 6.0, 200.0]})
    )

    voice_dir = tmp_path / "dayz-voice-fake"
    voice_dir.mkdir()
    vfile = voice_dir / "voice_history.jsonl"
    vfile.write_text(json.dumps({"kind": "spoken", "text": "Old line from earlier"}) + "\n")

    real_glob = __import__("glob").glob
    monkeypatch.setattr(
        "glob.glob",
        lambda pat: [str(vfile)] if "dayz-voice-" in pat else real_glob(pat),
    )

    sup._last_frost_poll = 0.0
    sup._poll_frost_bridge()
    # Seed read: offset starts at end, so nothing posted yet.
    assert sup._frost_pos == (100.0, 6.0, 200.0)

    with vfile.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"kind": "heard", "text": "Hey Ember want an alliance?"}) + "\n")
        fh.write(json.dumps({"kind": "spoken", "text": "Sure I am friendly"}) + "\n")
    sup._last_frost_poll = 0.0
    sup._poll_frost_bridge()
    snap = sup.feed.snapshot(10)
    texts = [s["text"] for s in snap if s.get("kind") == "human_voice"]
    assert texts == ["Hey Ember want an alliance?", "Sure I am friendly"]

    # Second poll with no new bytes posts nothing new.
    sup._last_frost_poll = 0.0
    sup._poll_frost_bridge()
    texts2 = [s["text"] for s in sup.feed.snapshot(10) if s.get("kind") == "human_voice"]
    assert texts2 == texts
    sup.stop()


def test_drop_trade_gift_wire():
    w = command_to_wire("drop_trade_gift", {"item": "Pear"})
    assert w["action"] == "drop_trade_gift" and w["param"] == "Pear"


def test_human_trade_falls_back_to_supply_parcel_when_inventory_empty():
    from dayz_ai_puppet.bots.negotiation import RelationshipBook, evaluate_negotiation

    book = RelationshipBook()
    r = evaluate_negotiation(
        book, "human_1", "Survivor", "got any water to trade?", [], 100.0, is_human=True
    )
    assert r["decision"] == "accept_trade" and r["trade_item"] == "SodaCan_Cola"
    r2 = evaluate_negotiation(book, "human_2", "Sam", "got any bandages?", [], 100.0, is_human=True)
    assert r2["trade_item"] == "BandageDressing"


def test_unacked_pending_command_not_overwritten_until_acked_or_timeout():
    settings = _settings(bots_base_dir="/tmp", bots_admin_port=0)
    from dayz_ai_puppet.bots.runtime import BotAgent

    sup = BotSupervisor.__new__(BotSupervisor)
    sup._pending = {}
    ag = BotAgent("bot1", "Ember", settings, 0)
    sup._queue_action(ag, {"action": "drop_trade_gift", "params": {"item": "Pear"}}, force=True)
    first_seq = sup._pending["bot1"][0]
    sup._queue_action(ag, {"action": "move", "params": {"duration": 3}})
    assert sup._pending["bot1"][0] == first_seq
    assert sup._pending["bot1"][2]["action"] == "drop_trade_gift"


def test_voice_relay_echo_filter():
    from dayz_ai_puppet.bots.runtime import should_bridge_spoken_text

    relayed = ["Hello survivor this is Ember"]
    assert not should_bridge_spoken_text("Hello survivor this is Ember", relayed)
    assert should_bridge_spoken_text("Hey can I have some water", relayed)
    assert not should_bridge_spoken_text("", relayed)


def test_ai_agent_directive_and_life_tracker(tmp_path):
    import time

    from dayz_ai_puppet.bots.directive import AI_AGENT_CORE_DIRECTIVE, LifeTracker
    from dayz_ai_puppet.bots.runtime import persona_decide_system, persona_social_system

    ds = persona_decide_system("Ember", "bold")
    ss = persona_social_system("Breeze", "cautious")
    assert "AI agent" in ds and "DayZ" in ds and "alive" in ds
    assert AI_AGENT_CORE_DIRECTIVE.split(".")[0] in ds
    assert "DayZ" in ss and "alive" in ss and "survival" in ss.lower()

    st = tmp_path / "active.json"
    hist = tmp_path / "history.jsonl"
    lt = LifeTracker(st, hist)
    now = time.time()
    assert lt.update("bot1", True, True, (10, 6, 10), now) == 0.0
    alive_s = lt.update("bot1", True, True, (15, 6, 10), now + 120.0)
    assert abs(alive_s - 120.0) < 0.1
    lt.update("bot1", False, False, (15, 6, 10), now + 150.0)
    # Repeated dead updates must not append duplicate life records.
    lt.update("bot1", False, False, (15, 6, 10), now + 160.0)
    # Respawn starts new life cleanly.
    lt.update("bot1", True, True, (20, 6, 20), now + 180.0)
    stats = lt.stats(now + 200.0, {"bot1"})
    assert stats["completed_lives_total"] == 1 and stats["currently_alive_bots"] == 1
    assert abs(stats["mean_lifetime_recent_s"] - 150.0) < 0.2

    # Persist across new tracker instance (restart survival).
    lt2 = LifeTracker(st, hist)
    lt2.update("bot1", True, True, (25, 6, 20), now + 200.0)
    assert lt2.stats(now + 200.0)["currently_alive_bots"] == 1


def _bare_supervisor(tmp_path):
    settings = _settings(bots_base_dir=str(tmp_path), bots_admin_port=0)
    sup = BotSupervisor.__new__(BotSupervisor)
    return settings, sup


def test_bot_experience_death_kill_and_milestone(tmp_path):
    from dayz_ai_puppet.bots.runtime import BotAgent

    settings, sup = _bare_supervisor(tmp_path)
    ag = BotAgent("bot1", "Ember", settings, 0, base_dir=tmp_path)
    gs_alive = GameState(
        connected=True, health=80.0, position=(100.0, 6.0, 200.0), zombies_killed=0
    )
    sup._note_experience(ag, gs_alive, True, 10.0)
    gs_killed = GameState(
        connected=True, health=80.0, position=(100.0, 6.0, 200.0), zombies_killed=2
    )
    sup._note_experience(ag, gs_killed, True, 60.0)
    # Kill delta recorded once, no duplicate on repeat ticks.
    kills = [x for x in ag.experience.lessons if x.event_type == "kill"]
    assert len(kills) == 1 and "2 infected" in kills[0].summary
    # Milestone at 1800s.
    sup._note_experience(ag, gs_killed, True, 1801.0)
    assert any(
        x.event_type == "survive" and "30 minutes" in x.summary for x in ag.experience.lessons
    )
    # Death: bleeding + low blood => blood loss, recorded once per life.
    gs_dead = GameState(
        connected=True,
        health=0.0,
        bleeding=True,
        blood=1200.0,
        position=(100.0, 6.0, 200.0),
        zombies_killed=2,
    )
    sup._note_experience(ag, gs_dead, False, -1.0)
    sup._note_experience(ag, gs_dead, False, -1.0)
    deaths = [x for x in ag.experience.lessons if x.event_type == "death"]
    assert len(deaths) == 1
    assert "blood loss" in deaths[0].summary
    # Survives restart: memory reloads from disk.
    ag2 = BotAgent("bot1", "Ember", settings, 0, base_dir=tmp_path)
    assert len(ag2.experience.lessons) == len(ag.experience.lessons)


def test_bot_experience_no_retroactive_spam_on_long_life(tmp_path):
    from dayz_ai_puppet.bots.runtime import BotAgent

    settings, sup = _bare_supervisor(tmp_path)
    ag = BotAgent("bot2", "Ash", settings, 0, base_dir=tmp_path)
    # A 66-hour-old life with 37 pre-existing kills: first tick must record
    # nothing retroactive, and later ticks only record new events.
    gs = GameState(connected=True, health=90.0, position=(10.0, 6.0, 10.0), zombies_killed=37)
    for _ in range(5):
        sup._note_experience(ag, gs, True, 240_000.0)
    assert ag.experience.lessons == []
    gs2 = GameState(connected=True, health=90.0, position=(10.0, 6.0, 10.0), zombies_killed=38)
    sup._note_experience(ag, gs2, True, 240_001.0)
    kills = [x for x in ag.experience.lessons if x.event_type == "kill"]
    assert len(kills) == 1 and "1 infected" in kills[0].summary


def test_bot_experience_lesson_lines_and_prompt(tmp_path):
    from dayz_ai_puppet.bots.runtime import BotAgent, persona_decide_system

    settings, sup = _bare_supervisor(tmp_path)
    ag = BotAgent("bot1", "Ember", settings, 0, base_dir=tmp_path)
    assert "lessons" in persona_decide_system("Ember", "bold")
    gs = GameState(connected=True, health=90.0, position=(100.0, 6.0, 200.0))
    assert sup._lesson_lines(ag, gs) == []
    far = GameState(connected=True, health=0.0, position=(9000.0, 6.0, 9000.0))
    ag.experience.record_death("infected", far.position, lesson_learned="avoid the forest")
    # Far-away death still surfaces (recent deaths are always relevant).
    lines = sup._lesson_lines(ag, gs)
    assert any("avoid the forest" in x for x in lines)
    # Nearby successes surface too, deduped and capped.
    for i in range(8):
        ag.experience.record_success("kill", (101.0, 6.0, 201.0), f"kill lesson {i}")
    lines = sup._lesson_lines(ag, gs, limit=4)
    assert len(lines) == 4 and len(set(lines)) == 4


def test_experience_memory_prunes(tmp_path):
    from dayz_ai_puppet.memory.experience import ExperienceMemory

    mem = ExperienceMemory(str(tmp_path / "exp.json"), max_lessons=20)
    for i in range(30):
        mem.record_success("kill", (float(i), 0.0, 0.0), f"l{i}")
    assert len(mem.lessons) == 20
    assert mem.lessons[-1].summary == "l29"
    mem2 = ExperienceMemory(str(tmp_path / "exp.json"), max_lessons=20)
    assert len(mem2.lessons) == 20
