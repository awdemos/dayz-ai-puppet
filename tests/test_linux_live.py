import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image

from dayz_ai_puppet.agent.kimi import DayZAgent
from dayz_ai_puppet.config import Settings
from dayz_ai_puppet.input.controller import DayZInput, _find_xdotool
from dayz_ai_puppet.loop import DayZAILoop
from dayz_ai_puppet.server.state_client import GameState, ServerStateClient
from dayz_ai_puppet.vision.capture import DayZVision, parse_xdotool_geometry


class FakeX11Driver:
    def __init__(self):
        self.down = []
        self.up = []
        self.pressed = []
        self.mouse = []
        self.moves = []
        self.focused = []

    def key_down(self, k):
        self.down.append(k)

    def key_up(self, k):
        self.up.append(k)

    def press(self, k):
        self.pressed.append(k)

    def mouse_down(self, button="left"):
        self.mouse.append(("down", button))

    def mouse_up(self, button="left"):
        self.mouse.append(("up", button))

    def relative_move(self, dx, dy):
        self.moves.append((dx, dy))

    def focus_window(self, title):
        self.focused.append(title)
        return True


class TestLinuxInputBackend:
    def test_auto_selects_x11_when_no_pydirectinput(self):
        with patch("dayz_ai_puppet.input.controller.pydirectinput", None):
            inp = DayZInput(driver=FakeX11Driver())
            assert inp._use_x11 is True

    def test_x11_move_and_look_and_emergency_stop(self):
        drv = FakeX11Driver()
        inp = DayZInput(backend="x11", driver=drv)
        inp.move_axis(forward=1, right=1, duration=0.0)
        assert set(drv.down) == {"w", "d"}
        assert set(drv.up) == {"w", "d"}
        assert inp._active_keys == set()

        inp.look(delta_x=15, delta_y=-8)
        assert drv.moves[-1] == (15, -8)

        inp.interact()
        inp.shoot(duration=0.0)
        assert "f" in drv.pressed
        assert ("down", "left") in drv.mouse and ("up", "left") in drv.mouse

        inp.run_start()
        inp._active_keys.add("w")
        inp.emergency_stop()
        assert inp._active_keys == set()
        assert "shift" in drv.up and "w" in drv.up
        assert ("up", "left") in drv.mouse

    def test_focus_delegates_to_driver(self):
        drv = FakeX11Driver()
        inp = DayZInput(backend="x11", driver=drv, window_name="DayZ")
        assert inp.focus_puppet_window() is True
        assert drv.focused == ["DayZ"]


class TestVisionWindowAndBlank:
    def test_parse_xdotool_geometry(self):
        txt = "X=120\nY=45\nWIDTH=1280\nHEIGHT=720\nSCREEN=0\n"
        assert parse_xdotool_geometry(txt) == {
            "left": 120, "top": 45, "width": 1280, "height": 720,
        }

    def test_parse_bad_geometry_returns_none(self):
        assert parse_xdotool_geometry("garbage") is None

    def test_mss_monitor_fallback_when_xget_fails(self):
        vis = DayZVision(width=640, height=360, window_name="DayZ")
        vis._window_id = lambda: 555
        vis._grab_xgetimage = lambda wid: None
        mock_sct = MagicMock()
        shot = MagicMock(size=(1280, 720), bgra=b"\x00" * (1280 * 720 * 4))
        mock_sct.grab.return_value = shot
        real_img = Image.new("RGB", (1280, 720), (90, 120, 40))
        with patch("dayz_ai_puppet.vision.capture.mss") as mock_mss:
            mock_mss.mss.return_value.__enter__ = MagicMock(return_value=mock_sct)
            mock_mss.mss.return_value.__exit__ = MagicMock(return_value=False)
            with patch("dayz_ai_puppet.vision.capture.Image.frombytes", return_value=real_img):
                out = vis.capture()
        assert mock_sct.grab.call_args[0][0] == mock_sct.monitors[vis.monitor]
        assert out.size == (640, 360)
        assert vis.last_capture_blank is False

    def test_black_frame_flag(self):
        vis = DayZVision()
        assert vis.image_is_black(Image.new("RGB", (32, 32), (0, 0, 0))) is True
        assert vis.image_is_black(Image.new("RGB", (32, 32), (10, 20, 30))) is False


class TestAgentOAuthAndTemperature:
    def test_temperature_omitted_by_default_and_token_refreshed(self, tmp_path):
        tok_file = tmp_path / "creds.json"
        tok_file.write_text(json.dumps({"access_token": "token-one"}))
        with patch("dayz_ai_puppet.agent.kimi.OpenAI") as mock_openai_cls:
            mock_client = MagicMock()
            mock_openai_cls.return_value = mock_client
            mock_client.chat.completions.create.return_value = SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='{"action":"stop"}'))]
            )
            s = Settings(kimi_api_key="initial", kimi_token_file=str(tok_file))
            agent = DayZAgent(s)
            agent.decide("data:image/jpeg;base64,abc")
            assert mock_client.api_key == "token-one"
            assert "temperature" not in mock_client.chat.completions.create.call_args.kwargs

            tok_file.write_text(json.dumps({"access_token": "token-two"}))
            s2 = Settings(
                kimi_api_key="initial",
                kimi_token_file=str(tok_file),
                kimi_temperature=0.5,
            )
            agent2 = DayZAgent(s2)
            agent2.decide("data:image/jpeg;base64,abc")
            assert mock_client.api_key == "token-two"
            assert mock_client.chat.completions.create.call_args.kwargs["temperature"] == 0.5


class TestStateClientFileOnlyAndConnected:
    def test_empty_url_skips_http(self, tmp_path):
        sf = tmp_path / "state.json"
        sf.write_text(json.dumps({"health": 77, "connected": True}))
        client = ServerStateClient(url="", fallback_file=str(sf))
        client._client.get = MagicMock(side_effect=AssertionError("http must not be called"))
        gs = client.get_state()
        assert gs.health == 77 and gs.connected is True
        client.close()

    def test_connected_false_parsed(self):
        client = ServerStateClient(url="")
        assert client._parse_state({"health": 0, "connected": False}).connected is False
        client.close()


class TestLoopGuards:
    def test_disconnected_skips_decision_and_stops_input(self):
        with patch("dayz_ai_puppet.loop.DayZVision"), \
             patch("dayz_ai_puppet.loop.DayZInput"), \
             patch("dayz_ai_puppet.loop.DayZAgent"), \
             patch("dayz_ai_puppet.loop.ExperienceMemory"), \
             patch("dayz_ai_puppet.loop.GPSNavigator"), \
             patch("dayz_ai_puppet.loop.ServerStateClient"):
            s = Settings(kimi_api_key="t", memory_path="/tmp/t_loop_m.json")
            loop = DayZAILoop(s)
        loop.server.get_state.return_value = GameState(connected=False, health=100)
        loop.tick()
        loop.input_ctrl.emergency_stop.assert_called_once()
        loop.agent.decide.assert_not_called()
        assert loop.vision.capture_base64.call_count == 0


def test_find_xdotool_callable():
    assert _find_xdotool() is None or isinstance(_find_xdotool(), str)


def test_window_id_lookup_and_xgetimage_capture():
    vis = DayZVision(width=640, height=360, window_name="DayZ")
    fake_img = Image.new("RGB", (1280, 720), (80, 110, 60))
    with patch.object(DayZVision, "_window_id", return_value=987), \
         patch.object(DayZVision, "_grab_xgetimage", return_value=fake_img), \
         patch("dayz_ai_puppet.vision.capture.mss") as mock_mss:
        out = vis.capture()
        assert out.size == (640, 360)
        assert mock_mss.mss.call_count == 0
        assert vis.last_capture_blank is False


class TestX11FocusSelection:
    def test_focus_window_prefers_exact_non_launcher_title(self, monkeypatch):
        import subprocess as sp

        from dayz_ai_puppet.input.controller import _X11Driver

        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)
            if cmd[1] == "search":
                return sp.CompletedProcess(cmd, 0, stdout="111\n222\n", stderr="")
            if cmd[1] == "getwindowname":
                return sp.CompletedProcess(
                    cmd, 0, stdout=("DayZ Launcher" if cmd[-1] == "111" else "DayZ"), stderr=""
                )
            return sp.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr(
            "dayz_ai_puppet.input.controller._find_xdotool", lambda: "/usr/bin/xdotool"
        )
        monkeypatch.setattr("dayz_ai_puppet.input.controller.subprocess.run", fake_run)
        drv = _X11Driver(display=":1")
        assert drv.focus_window("DayZ") is True
        focus_calls = [c for c in calls if c[1] in ("windowfocus", "windowactivate")]
        assert focus_calls and all(c[-1] == "222" for c in focus_calls)


class TestUInputDriver:
    def test_auto_uses_uinput_when_device_writable(self, monkeypatch):
        import dayz_ai_puppet.input.controller as ctrl

        monkeypatch.setattr(ctrl, "pydirectinput", None)
        monkeypatch.setattr(ctrl, "_uinput_available", lambda: True)
        created = ctrl._UInputDriver(display=":1")
        monkeypatch.setattr(ctrl, "_UInputDriver", lambda display="": created)
        inp = DayZInput(backend="auto")
        assert inp._driver is created

    def test_uinput_emits_evdev_frames_and_closes(self, monkeypatch):
        import dayz_ai_puppet.input.controller as ctrl

        ioctls = []
        writes = []
        next_fd = iter([101, 102])
        monkeypatch.setattr(ctrl.os, "open", lambda *a: next(next_fd))
        monkeypatch.setattr(ctrl.fcntl, "ioctl", lambda fd, req, arg=0: ioctls.append(req))
        monkeypatch.setattr(ctrl.os, "write", lambda fd, data: writes.append(data) or len(data))
        closed = []
        monkeypatch.setattr(ctrl.os, "close", lambda fd: closed.append(fd))
        monkeypatch.setattr(ctrl.time, "sleep", lambda s: None)

        drv = ctrl._UInputDriver(display=":1")
        drv.key_down("w")
        drv.key_up("w")
        drv.mouse_down("left")
        drv.mouse_up("left")
        drv.relative_move(15, -5)

        assert all(len(w) == 24 for w in writes)
        import struct

        parsed = [struct.unpack("<qqHHi", w) for w in writes]
        # Each action emits its evdev event followed by SYN_REPORT.
        types_codes = [(p[2], p[3], p[4]) for p in parsed]
        assert (1, 17, 1) in types_codes
        assert (1, 17, 0) in types_codes
        assert (1, 0x110, 1) in types_codes
        assert (2, 0, 15) in types_codes and (2, 1, -5) in types_codes
        assert types_codes[-1] == (0, 0, 0)
        drv.close()
        assert closed == [101, 102]


class TestServerCommandBridge:
    def test_move_look_stop_commands_written_atomically(self, tmp_path):
        from dayz_ai_puppet.agent.actions import Action, ActionType

        cmd_file = tmp_path / "command.json"
        settings = Settings(server_command_file=str(cmd_file), kimi_api_key="x")
        settings.reflex_enabled = False
        with patch("dayz_ai_puppet.loop.DayZAgent") as mock_agent:
            mock_agent.return_value = MagicMock()
            loop = DayZAILoop(settings)

        loop._execute_action(
            Action(type=ActionType.MOVE, params={"forward": 1, "right": 0, "duration": 2.0})
        )
        data1 = json.loads(cmd_file.read_text())
        assert 1 <= data1["seq"] < 2147483647
        assert data1["action"] == "move"
        assert data1["distance"] == 10.0  # 1.0 * 2.0s * 5.0 m/s
        assert data1["right"] == 0.0
        assert data1["yaw_delta"] == 0.0

        loop._execute_action(Action(type=ActionType.LOOK, params={"yaw": 45, "pitch": 0}))
        data2 = json.loads(cmd_file.read_text())
        assert data2["seq"] > data1["seq"]
        assert data2["distance"] == 0.0
        assert data2["yaw_delta"] == 45.0

        loop._execute_action(Action(type=ActionType.STOP, params={}))
        data3 = json.loads(cmd_file.read_text())
        assert data3["action"] == "stop"
        assert data3["seq"] > data2["seq"]
        assert not list(tmp_path.glob("*.tmp"))


class TestMacStudioPlanner:
    def test_extract_json_top_level_array(self):
        agent = DayZAgent(Settings(kimi_api_key="x"))
        text = (
            '```json\n[{"action":"move","params":{"forward":1}}, '
            '{"action":"look","params":{"yaw":30}}]\n```'
        )
        actions = agent._parse_response(text)
        assert len(actions) == 2
        assert actions[0].type.value == "move"
        assert actions[1].params["yaw"] == 30

    def test_planner_decide_sends_text_only_and_parses(self):
        settings = Settings(
            kimi_api_key="cloud",
            planner_base_url="http://192.168.2.9:8331/v1",
            planner_model="ThinkingCap-Qwen4-35B-A3B-Q4_K_M",
        )
        agent = DayZAgent(settings)
        mock_client = MagicMock()
        resp = MagicMock()
        resp.choices = [MagicMock()]
        resp.choices[0].message.content = (
            '{"thought":"walk","action":"move","params":{"forward":1,"duration":2}}'
        )
        mock_client.chat.completions.create.return_value = resp
        agent.text_client = mock_client

        actions = agent.decide("", {"health": 90, "position": [10, 1, 20]}, [])
        assert len(actions) == 1
        assert actions[0].type.value == "move"
        kw = mock_client.chat.completions.create.call_args.kwargs
        assert kw["model"] == "ThinkingCap-Qwen4-35B-A3B-Q4_K_M"
        assert kw["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}
        assert len(kw["messages"]) == 2
        assert isinstance(kw["messages"][1]["content"], str)

    def test_loop_planner_tick_skips_capture(self, tmp_path):
        settings = Settings(
            kimi_api_key="x",
            server_command_file=str(tmp_path / "cmd.json"),
            server_state_file="",
            planner_base_url="http://192.168.2.9:8331/v1",
            vision_every_n_ticks=0,
            reflex_enabled=False,
        )
        settings.server_state_url = ""
        loop = DayZAILoop(settings)
        loop.agent = MagicMock()
        loop.agent.has_planner.return_value = True
        loop.agent.decide.return_value = []
        loop.vision = MagicMock()
        loop.server = MagicMock()
        loop.server.get_state.return_value = GameState(connected=True)
        loop.tick()
        loop.vision.capture_base64.assert_not_called()
        assert loop.agent.decide.call_args.args[0] == ""

    def test_bridge_ignores_non_bridge_actions_without_os_keys(self, tmp_path):
        from dayz_ai_puppet.agent.actions import Action, ActionType

        settings = Settings(
            server_command_file=str(tmp_path / "cmd.json"), kimi_api_key="x", input_backend="uinput"
        )
        with patch("dayz_ai_puppet.loop.DayZAgent"):
            loop = DayZAILoop(settings)
        loop.input_ctrl = MagicMock()
        loop._execute_action(Action(type=ActionType.INVENTORY, params={}))
        loop.input_ctrl.toggle_inventory.assert_not_called()


class TestTisyNavigation:
    def test_tisy_landmark_coordinates_and_bearing(self):
        from dayz_ai_puppet.navigation.gps import GPSNavigator

        nav = GPSNavigator()
        lm = nav.find_landmark("tisy military base")
        assert lm is not None
        assert (lm.x, lm.z) == (1570, 14069)
        b, dist = nav.direction_to((13318, 5, 7001), "Tisy Military Base")
        assert 280 < b < 320  # northwest bearing
        assert 13000 < dist < 14500

    def test_nav_heading_error_and_goal_hot_reload(self, tmp_path):
        goal_file = tmp_path / "goal.json"
        goal_file.write_text('{"goal": "Reach Tisy alive", "prompt": "Avoid water"}')
        settings = Settings(
            server_command_file=str(tmp_path / "cmd.json"),
            nav_target_name="Tisy Military Base",
            agent_goal_file=str(goal_file),
            kimi_api_key="x",
        )
        with patch("dayz_ai_puppet.loop.DayZAgent"):
            loop = DayZAILoop(settings)
        goal, prompt = loop._current_goal_and_prompt()
        assert goal == "Reach Tisy alive" and prompt == "Avoid water"

        st = GameState(
            position=(13318.0, 5.0, 7001.0), direction=(1.0, 0.0, 0.0), terrain_ahead_20=50.0
        )
        err = loop._heading_error_to_target(st)
        assert abs(err) > 50

        # Hot-reload new goal content (write with newer mtime)
        import os as _os
        import time as _time
        goal_file.write_text('{"goal": "Loot nearby town first", "prompt": "Sneak"}')
        _os.utime(goal_file, (_time.time() + 5, _time.time() + 5))
        goal2, prompt2 = loop._current_goal_and_prompt()
        assert goal2 == "Loot nearby town first" and prompt2 == "Sneak"

    def test_loop_executes_llm_action_via_bridge_even_with_nav_target(self, tmp_path):
        import time as _time

        cmd_file = tmp_path / "command.json"
        st_file = tmp_path / "state.json"
        st_file.write_text(json.dumps(GameState(position=(100, 5, 100)).to_dict()))
        settings = Settings(
            server_command_file=str(cmd_file),
            server_state_file=str(st_file),
            nav_target_name="Tisy Military Base",
            agent_goal="Head to Tisy",
            kimi_api_key="x",
            input_backend="uinput",
            reflex_enabled=False,
        )
        settings.server_state_url = ""
        from dayz_ai_puppet.agent.actions import Action, ActionType

        with patch("dayz_ai_puppet.loop.DayZAgent") as mock_agent_cls:
            inst = MagicMock()
            inst.has_planner.return_value = True
            inst.decide.return_value = [Action(type=ActionType.LOOK, params={"yaw": 60})]
            mock_agent_cls.return_value = inst
            loop = DayZAILoop(settings)
            loop.tick()
        data = json.loads(cmd_file.read_text())
        assert data["yaw_delta"] == 60.0
        _time.time()


class TestSurvivalBridgeActions:
    def test_loot_eat_drink_heal_commands_via_bridge(self, tmp_path):
        from dayz_ai_puppet.agent.actions import Action, ActionType

        cmd_file = tmp_path / "command.json"
        settings = Settings(
            server_command_file=str(cmd_file), kimi_api_key="x", input_backend="uinput"
        )
        with patch("dayz_ai_puppet.loop.DayZAgent"):
            loop = DayZAILoop(settings)
        loop.input_ctrl = MagicMock()

        expected = [
            (ActionType.LOOT, "loot"),
            (ActionType.INTERACT, "loot"),
            (ActionType.EAT, "eat"),
            (ActionType.DRINK, "drink"),
            (ActionType.HEAL, "heal"),
        ]
        last_seq = 0
        for atype, name in expected:
            loop._execute_action(Action(type=atype, params={}))
            data = json.loads(cmd_file.read_text())
            assert data["action"] == name
            assert data["seq"] > last_seq
            last_seq = data["seq"]
        loop.input_ctrl.toggle_inventory.assert_not_called()
        loop.input_ctrl.interact.assert_not_called()

    def test_nearby_items_in_state_and_prompt(self):
        raw = GameState(nearby_items=["Pear (4m N)", "KitchenKnife (9m NE)"]).to_dict()
        assert raw["nearby_items"] == ["Pear (4m N)", "KitchenKnife (9m NE)"]
        client = ServerStateClient(url="", fallback_file="")
        parsed = client._parse_state({"position": [1, 2, 3], "nearby_items": ["Apple (2m W)"]})
        assert parsed.nearby_items == ["Apple (2m W)"]

        from dayz_ai_puppet.agent.prompts import format_game_state

        txt = format_game_state(
            100, 5000, 500, 500, nearby_items=["Pear (4m N)", "KitchenKnife (9m NE)"]
        )
        assert "Pear (4m N)" in txt and "KitchenKnife (9m NE)" in txt


def test_compass_and_landmarks_in_loop(tmp_path):
    settings = Settings(kimi_api_key="x")
    with patch("dayz_ai_puppet.loop.DayZAgent"):
        loop = DayZAILoop(settings)
    assert loop._compass(0) == "N"
    assert loop._compass(45) == "NE"
    assert loop._compass(302) == "NW"


class TestFullPlayBridgeMapping:
    def test_inventory_stance_combat_and_weapon_mappings(self, tmp_path):
        from dayz_ai_puppet.agent.actions import Action, ActionType

        cmd_file = tmp_path / "command.json"
        settings = Settings(
            server_command_file=str(cmd_file), kimi_api_key="x", input_backend="uinput"
        )
        with patch("dayz_ai_puppet.loop.DayZAgent"):
            loop = DayZAILoop(settings)
        loop.input_ctrl = MagicMock()

        cases = [
            (ActionType.EQUIP, {"item": "KitchenKnife"}, "equip", "KitchenKnife"),
            (ActionType.INVENTORY, {}, "equip", ""),
            (ActionType.DROP, {"item": "Chemlight_Yellow"}, "drop", "Chemlight_Yellow"),
            (ActionType.CROUCH, {}, "stance", "crouch"),
            (ActionType.PRONE, {}, "stance", "prone"),
            (ActionType.STANCE, {"stance": "stand"}, "stance", "stand"),
            (ActionType.SHOOT, {}, "shoot", ""),
            (ActionType.ATTACK, {}, "attack", ""),
        ]
        prev_seq = 0
        for atype, params, exp_action, exp_param in cases:
            loop._execute_action(Action(type=atype, params=params))
            data = json.loads(cmd_file.read_text())
            assert data["action"] == exp_action
            assert data["param"] == exp_param
            assert data["seq"] > prev_seq
            prev_seq = data["seq"]
        loop.input_ctrl.shoot.assert_not_called()
        loop.input_ctrl.crouch.assert_not_called()
        loop.input_ctrl.toggle_inventory.assert_not_called()

    def test_stance_and_last_result_in_game_state(self):
        client = ServerStateClient(url="", fallback_file="")
        st = client._parse_state(
            {"position": [1, 2, 3], "stance": "crouch", "last_action_result": "looted KitchenKnife"}
        )
        assert st.stance == "crouch"
        assert st.last_action_result == "looted KitchenKnife"
        assert st.to_dict()["last_action_result"] == "looted KitchenKnife"


class TestBridgeCoachAndBearing:
    def _make_loop(self, tmp_path):
        cmd_file = tmp_path / "command.json"
        settings = Settings(
            server_command_file=str(cmd_file), kimi_api_key="x", input_backend="uinput"
        )
        with patch("dayz_ai_puppet.loop.DayZAgent"):
            loop = DayZAILoop(settings)
        return loop, cmd_file

    def test_coach_eats_when_hungry_with_food(self, tmp_path):
        loop, cmd_file = self._make_loop(tmp_path)
        gs = GameState(energy=150.0, inventory=["Apple", "TShirt_White"])
        assert loop._run_bridge_coach(gs) is True
        data = json.loads(cmd_file.read_text())
        assert data["action"] == "eat"
        # Cooldown prevents immediate second eat
        assert loop._run_bridge_coach(gs) is False

    def test_coach_attacks_close_zombie_and_equips_weapon(self, tmp_path):
        loop, cmd_file = self._make_loop(tmp_path)
        gs = GameState(
            hands_item="KitchenKnife",
            stance="crouch",
            nearby_entities=[{"type": "Zombie", "distance": 2.0}],
        )
        assert loop._run_bridge_coach(gs) is True
        # Close zombie uses attack (or stance stand first? coach sends stance then attack)
        data = json.loads(cmd_file.read_text())
        assert data["action"] == "attack"

        gs2 = GameState(hands_item="", inventory=["KitchenKnife"])
        assert loop._run_bridge_coach(gs2) is True
        assert json.loads(cmd_file.read_text())["action"] == "equip"

    def test_move_with_nav_target_writes_heading_bearing(self, tmp_path):
        from dayz_ai_puppet.agent.actions import Action, ActionType

        loop, cmd_file = self._make_loop(tmp_path)
        loop.nav_target = loop.navigator.find_landmark("Tisy Military Base")
        loop._target_bearing_deg = 290.0
        loop._execute_action(Action(type=ActionType.MOVE, params={"forward": 1, "duration": 4}))
        data = json.loads(cmd_file.read_text())
        assert data["action"] == "move"
        assert data["heading_bearing"] == 290.0
        assert data["distance"] == 20.0


class TestLookThrottleAndAuditLog:
    def test_consecutive_looks_throttled_to_move(self, tmp_path):
        import time as _t

        from dayz_ai_puppet.agent.actions import Action, ActionType

        cmd_file = tmp_path / "command.json"
        settings = Settings(server_command_file=str(cmd_file), kimi_api_key="x")
        with patch("dayz_ai_puppet.loop.DayZAgent"):
            loop = DayZAILoop(settings)
        loop.nav_target = loop.navigator.find_landmark("Tisy Military Base")
        loop._target_bearing_deg = 285.0

        loop._execute_action(Action(type=ActionType.LOOK, params={"yaw": 45}))
        d1 = json.loads(cmd_file.read_text())
        assert d1["yaw_delta"] == 45.0

        loop._execute_action(Action(type=ActionType.LOOK, params={"yaw": -90}))
        d2 = json.loads(cmd_file.read_text())
        assert d2["distance"] == 12.0 and d2["yaw_delta"] == 0.0
        assert d2["heading_bearing"] == 285.0
        _t.time()

        # After a MOVE, look allowed again after cooldown
        loop._last_look_cmd_time = _t.monotonic() - 10.0
        loop._execute_action(Action(type=ActionType.MOVE, params={"forward": 1, "duration": 2}))
        loop._execute_action(Action(type=ActionType.LOOK, params={"yaw": 30}))
        assert json.loads(cmd_file.read_text())["yaw_delta"] == 30.0

    def test_jsonl_audit_log_written(self, tmp_path):
        from dayz_ai_puppet.agent.actions import Action, ActionType

        audit = tmp_path / "logs" / "audit.jsonl"
        settings = Settings(
            server_command_file=str(tmp_path / "command.json"),
            decision_log_file=str(audit),
            agent_goal="Learn survival skills",
            kimi_api_key="x",
        )
        with patch("dayz_ai_puppet.loop.DayZAgent"):
            loop = DayZAILoop(settings)
        loop._execute_action(Action(type=ActionType.EQUIP, params={"item": "KitchenKnife"}))
        loop._write_audit_record(
            "Learn survival skills",
            GameState(
                health=95, energy=400, stance="crouch", last_action_result="equipped KitchenKnife"
            ),
            [Action(type=ActionType.EQUIP, params={"item": "KitchenKnife"})],
            True,
        )
        lines = audit.read_text().strip().splitlines()
        assert len(lines) == 1
        rec = json.loads(lines[0])
        assert rec["goal"] == "Learn survival skills"
        assert rec["stance"] == "crouch"
        assert rec["coach_or_bridge"]["action"] == "equip"


def test_zombies_killed_state_parse_and_export():
    st = ServerStateClient(url="")._parse_state({"position": [1, 2, 3], "zombies_killed": 2})
    assert st.zombies_killed == 2 and st.to_dict()["zombies_killed"] == 2


def test_tracked_zombie_coach_and_state_fields(tmp_path):
    cmd_file = tmp_path / "command.json"
    settings = Settings(server_command_file=str(cmd_file), kimi_api_key="x")
    with patch("dayz_ai_puppet.loop.DayZAgent"):
        loop = DayZAILoop(settings)
    st = ServerStateClient(url="")._parse_state(
        {
            "position": [1, 2, 3],
            "tracked_zombies_alive": 1,
            "tracked_target_dist": 7.5,
            "tracked_target_hp": 80.0,
        }
    )
    assert st.tracked_zombies_alive == 1 and st.tracked_target_dist == 7.5
    assert loop._run_bridge_coach(st) is True
    assert json.loads(cmd_file.read_text())["action"] == "attack"
