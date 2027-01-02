import json
import time
from unittest.mock import MagicMock

from dayz_ai_puppet.config import Settings
from dayz_ai_puppet.live.bridge import ServerBridge
from dayz_ai_puppet.live.dialogue import DialogueManager
from dayz_ai_puppet.live.planner import LivePlanner
from dayz_ai_puppet.live.policy import (
    SurvivalPolicy,
    WaypointDirector,
    parse_ground_item,
    parse_ground_items,
)
from dayz_ai_puppet.live.supervisor import argv_has_exe
from dayz_ai_puppet.live.voice import (
    clean_speech_text,
    parse_block_indices,
    parse_short_id_name,
    parse_short_so_to_source,
)
from dayz_ai_puppet.server.state_client import GameState


def _p() -> SurvivalPolicy:
    return SurvivalPolicy(planner_min_interval_s=5.0)


def test_ground_item_parsing():
    assert parse_ground_item("KitchenKnife (9m W)") is not None
    gi = parse_ground_item("KitchenKnife (9m W)")
    assert gi.distance_m == 9 and gi.bearing_deg == 270
    assert parse_ground_item("bad string") is None
    items = parse_ground_items(["Pajka (28m N)", "junk"])
    assert len(items) == 1 and items[0].bearing_deg == 0


def test_policy_disconnected_dead_and_survival_reflexes():
    p = _p()
    assert p.step(GameState(connected=False)).action is None
    assert p.step(GameState(health=0)).action is None

    gs = GameState(health=50, inventory=["BandageDressing"], water=800, energy=800)
    d = p.step(gs)
    assert d.action["action"] == "heal" and not d.ask_llm
    # cooldown blocks immediate second heal
    d2 = p.step(gs)
    assert d2.action is None or d2.action["action"] != "heal"

    gs2 = GameState(water=200, inventory=["WaterBottle"], hands_item="KitchenKnife")
    assert p.step(gs2).action["action"] == "drink"
    gs3 = GameState(energy=200, inventory=["Pear"], hands_item="KitchenKnife", water=900)
    assert p.step(gs3).action["action"] == "eat"


def test_policy_speaking_holds_position_and_defends_close_zombie():
    p = _p()
    gs = GameState(health=100)
    d1 = p.step(gs, speaking=True)
    assert d1.action == {"action": "stop", "params": {}}
    d2 = p.step(gs, speaking=True)
    assert d2.action is None and d2.reason == "speaking_hold"
    gs.nearby_entities = [{"type": "Zombie", "distance": 2.0, "bearing": 90.0}]
    assert p.step(gs, speaking=True).action["action"] == "attack"


def test_policy_loot_and_no_autonomous_move_to_item():
    p = _p()
    gs = GameState(hands_item="KitchenKnife", nearby_items=["SodaCan_Cola (5m E)"])
    d = p.step(gs)
    assert d.action["action"] == "loot" and d.action["params"]["item"] == "SodaCan_Cola"

    # Mid-distance loot no longer triggers an autonomous move: the LLM
    # planner decides whether to walk to it.
    p2 = _p()
    p2._last_llm_time = time.monotonic()
    gs2 = GameState(
        hands_item="KitchenKnife", nearby_items=["KitchenKnife (30m N)"], move_remaining=0.0
    )
    d2 = p2.step(gs2, waypoint=(180.0, 500.0, "Town"))
    assert d2.action is None and d2.reason == "awaiting_plan"


def test_policy_llm_cadence_and_waypoint_travel():
    p = _p()
    gs = GameState(hands_item="KitchenKnife", move_remaining=0.0)
    d1 = p.step(gs, waypoint=(90.0, 600.0, "Chernogorsk"))
    assert d1.ask_llm is True
    # Between planner calls the bot waits instead of auto-moving.
    d2 = p.step(gs, waypoint=(90.0, 600.0, "Chernogorsk"))
    assert d2.action is None and d2.reason == "awaiting_plan"
    gs.move_remaining = 10.0
    d3 = p.step(gs, waypoint=(90.0, 600.0, "Chernogorsk"))
    assert d3.action is None  # still walking segment


def test_waypoint_director_cycles_targets():
    wd = WaypointDirector()
    name1, x1, _, b, d = wd.target_for((6600.0, 10.0, 2600.0))
    assert name1 and d >= 0 and 0 <= b < 360


def test_bridge_single_writer_and_move_bearing(tmp_path):
    cf = tmp_path / "cmd.json"
    cf.write_text(json.dumps({"seq": 500}))
    b = ServerBridge(str(cf), str(tmp_path / "state.json"))
    p1 = b.apply("move", {"forward": 1, "duration": 4, "heading_bearing": 123.0})
    assert p1["seq"] > 500 and p1["distance"] == 20.0 and p1["heading_bearing"] == 123.0
    p2 = b.apply("unknown_action", {})
    assert p2["action"] == "stop" and p2["seq"] > p1["seq"]
    assert not list(tmp_path.glob("*.tmp"))
    b.close()


def test_pactl_parsers_and_speech_filter():
    sources = parse_short_id_name("64\talsa_input.foo\n65\tdayz_ai_voice_src\n")
    assert sources[65] == "dayz_ai_voice_src"
    so_map = parse_short_so_to_source("6578\t6656\t6572\tPipeWire\ts16le 1ch 16000Hz\n")
    assert so_map[6578] == 6656
    blocks = (
        'Source Output #6578\n\tCorked: no\n\t\tapplication.name = "DayZ"\n'
        "Source Output #99\n\tCorked: yes\n"
    )
    assert parse_block_indices(blocks, "Source Output #", 'application.name = "DayZ"') == [6578]

    assert clean_speech_text("Thanks for watching.") == ""
    assert clean_speech_text("the the the the the the") == ""
    assert clean_speech_text("you") == ""
    assert clean_speech_text("Hey survivor, got any water?") == "Hey survivor, got any water?"
    assert clean_speech_text("Thank you, friend.") == "Thank you, friend."
    assert clean_speech_text("Come unto me, all ye that labor and are heavy laden") == ""
    assert clean_speech_text("all of it, all of it") == ""
    assert clean_speech_text("the the the") == ""


def test_dialogue_manager_generates_reply_and_speaks():
    planner = MagicMock()
    planner.reply_speech.return_value = "Hey back, I am friendly"
    voice = MagicMock()
    voice.is_speaking = __import__("threading").Event()
    dm = DialogueManager(planner, voice, lambda: GameState(), cooldown_s=0.0)
    dm.start()
    dm.enqueue_heard("hello friend")
    time.sleep(0.5)
    dm.stop()
    assert voice.speak.called and voice.speak.call_args.args[0] == "Hey back, I am friendly"


def test_live_planner_parses_and_sanitizes():
    settings = Settings(kimi_api_key="x", planner_base_url="http://192.168.2.9:8331/v1")
    p = LivePlanner(settings)
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[
        0
    ].message.content = '{"thought":"walk","action":"move","params":{"forward":1,"duration":3}}'
    p.client = MagicMock()
    p.client.chat.completions.create.return_value = resp
    d = p.decide(GameState())
    assert d["action"] == "move" and d["params"]["duration"] == 3
    assert p.client.chat.completions.create.call_args.kwargs["extra_body"] == {
        "chat_template_kwargs": {"enable_thinking": False}
    }

    resp.choices[0].message.content = '"Hey survivor, stay safe out here!"'
    s = p.reply_speech("hi there", GameState())
    assert '"' not in s and s.startswith("Hey survivor")


def test_admin_server_endpoints():
    import urllib.request

    from dayz_ai_puppet.live.admin import AdminServer

    calls = []
    srv = AdminServer(
        0,
        lambda: {"mode": "ok"},
        lambda t: calls.append(("say", t)),
        lambda p: calls.append(("prompt", p)),
        lambda t: calls.append(("test", t)) or True,
    )
    port = srv.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=5) as r:
            assert json.loads(r.read())["mode"] == "ok"

        def post(path, body):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.loads(r.read())

        assert post("/speak", {"text": "hello out loud"})["ok"] is True
        assert post("/speak", {"prompt": "greet nearby player"})["ok"] is True
        assert post("/test_player_voice", {"text": "got spare water?"})["ok"] is True
        assert calls == [
            ("say", "hello out loud"),
            ("prompt", "greet nearby player"),
            ("test", "got spare water?"),
        ]
    finally:
        srv.stop()


def test_argv_has_exe_matching():
    assert argv_has_exe(["S:\\steamapps\\common\\DayZ\\DayZ_x64.exe", "-connect=1"], "DayZ_x64.exe")
    assert not argv_has_exe(["bash", "-c", "pkill DayZ_x64.exe"], "DayZ_x64.exe")


def test_voice_speak_xtest_order(tmp_path):
    import wave as wmod
    from unittest.mock import patch as mpatch

    from dayz_ai_puppet.live.voice import VoiceSystem

    settings = Settings(kimi_api_key="x", voice_input_mode="xtest")
    calls = []
    vs = VoiceSystem(settings)
    vs.work_dir = tmp_path

    def fake_req(payload, timeout_s=0):
        wav_path = payload["wav_path"]
        with wmod.open(wav_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(22050)
            wf.writeframes(b"\x00\x00" * 22050)
        return {"ok": True}

    class FakeTTS:
        def request(self, payload, timeout_s=0):
            return fake_req(payload, timeout_s)

    vs.tts = FakeTTS()
    vs.route_dayz_mic = lambda: True
    vs.wm.find_dayz_window = lambda: 123
    vs.wm.focus_window_id = lambda wid: None
    vs.wm.key_down_key = lambda k: calls.append(("down", k))
    vs.wm.key_up_key = lambda k: calls.append(("up", k))

    with mpatch("dayz_ai_puppet.live.voice.subprocess.run") as mrun:
        mrun.return_value = MagicMock(returncode=0)
        res = vs.speak("Hello player nearby")
    assert res["ok"] is True
    assert calls[0] == ("down", "o") and calls[-1] == ("up", "o")
    assert vs.speak_count == 1 and vs.last_spoken == "Hello player nearby"


def test_policy_skips_junk_loot_and_escapes_when_stuck():
    from unittest.mock import patch

    p = SurvivalPolicy(planner_min_interval_s=5.0)
    t = [1000.0]
    p._last_llm_time = 1000.0
    gs = GameState(
        connected=True,
        health=100.0,
        position=[100.0, 6.0, 100.0],
        move_remaining=0.0,
        nearby_items=["CarRadiator (12m SW)"],
        last_action_result="move blocked by water/steep terrain ahead",
    )
    p._last_move_bearing = 225.0
    with patch("dayz_ai_puppet.live.policy.time.monotonic", side_effect=lambda: t[0]):
        d0 = p.step(gs, waypoint=(90.0, 500.0, "Town"))
        assert "CarRadiator" not in d0.reason
        t[0] += 2.0
        p.step(gs, waypoint=(90.0, 500.0, "Town"))
        t[0] += 2.0
        d1 = p.step(gs, waypoint=(90.0, 500.0, "Town"))
        assert d1.action is not None and d1.action["action"] == "move"
        assert "escape" in d1.reason
        assert d1.action["params"]["heading_bearing"] != 90.0
        t[0] += 0.5
        d2 = p.step(gs, waypoint=(90.0, 500.0, "Town"))
        assert "escape" in d2.reason and not d2.ask_llm


def test_policy_partial_stop_triggers_escape_faster():
    from unittest.mock import patch

    p = SurvivalPolicy(planner_min_interval_s=5.0)
    t = [1000.0]
    p._last_llm_time = 1000.0
    gs = GameState(
        connected=True,
        health=100.0,
        position=[100.0, 6.0, 100.0],
        move_remaining=0.0,
        last_action_result="move partial_stop against fence",
    )
    p._last_move_bearing = 0.0
    with patch("dayz_ai_puppet.live.policy.time.monotonic", side_effect=lambda: t[0]):
        p.step(gs)
        t[0] += 1.6
        p.step(gs)
        t[0] += 1.7
        d = p.step(gs)
        assert d.action is not None and d.action["action"] == "move"
        assert "escape" in d.reason
        assert d.action["params"]["heading_bearing"] == 90.0


def test_policy_drops_junk_when_inventory_full():
    from unittest.mock import patch

    p = SurvivalPolicy(planner_min_interval_s=5.0)
    t = [1000.0]
    p._last_llm_time = 1000.0
    gs = GameState(
        connected=True,
        health=100.0,
        energy=650.0,
        water=650.0,
        position=[100.0, 6.0, 100.0],
        move_remaining=0.0,
        inventory=["CarRadiator", "TShirt_White", "BandageDressing", "Apple"],
        hands_item="KitchenKnife",
        nearby_items=["Derringer (8m N)"],
        last_action_result="loot failed (inventory full or transfer refused): Derringer",
    )
    with patch("dayz_ai_puppet.live.policy.time.monotonic", side_effect=lambda: t[0]):
        d = p.step(gs)
        assert d.action is not None and d.action["action"] == "drop"
        assert d.action["params"]["item"] == "CarRadiator"
        assert "drop_junk" in d.reason
        gs.inventory.remove("CarRadiator")
        t[0] += 8.0
        gs.position = [103.0, 6.0, 100.0]
        d2 = p.step(gs)
        assert d2.action is not None and d2.action["action"] == "drop"
        assert d2.action["params"]["item"] == "TShirt_White"
        gs.inventory.remove("TShirt_White")
        t[0] += 8.0
        gs.position = [106.0, 6.0, 100.0]
        d3 = p.step(gs)
        assert d3.action is None


def test_parse_nearby_threats_from_flat_strings():
    from dayz_ai_puppet.live.policy import parse_nearby_threats

    gs = GameState(
        nearby_entities=[{}],
        nearby_targets=["Zombie (4m NE)", "Player (12m W)", "Garbage"],
    )
    ts = parse_nearby_threats(gs)
    assert len(ts) == 2
    assert ts[0]["type"] == "Zombie" and ts[0]["distance"] == 4.0 and ts[0]["bearing"] == 45.0
    assert ts[1]["type"] == "Player" and ts[1]["bearing"] == 270.0
