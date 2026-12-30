from __future__ import annotations

import json
from types import SimpleNamespace

from dayz_ai_puppet.live.bridge import ServerBridge
from dayz_ai_puppet.live.planner import ALLOWED_LLM_ACTIONS, LivePlanner


def _bridge(tmp_path):
    cmd = tmp_path / "command.json"
    dcmd = tmp_path / "drone_cmd.json"
    return (
        ServerBridge(
            str(cmd),
            str(tmp_path / "state.json"),
            drone_cmd_file=str(dcmd),
            drone_owner="ai:Frost",
        ),
        cmd,
        dcmd,
    )


def test_drone_claim_writes_drone_bridge_not_puppet_command(tmp_path):
    b, cmd, dcmd = _bridge(tmp_path)
    r1 = b.apply("drone", {"op": "claim", "_x": 1200.0, "_z": 3400.0, "radius": 30})
    assert r1["action"] == "claim_nearby"
    assert r1["owner"] == "ai:Frost"
    assert r1["x"] == 1200.0 and r1["z"] == 3400.0
    assert not cmd.exists()
    saved = json.loads(dcmd.read_text())
    assert saved["seq"] == r1["seq"]

    r2 = b.apply(
        "drone",
        {"op": "goto", "heading_bearing": 90.0, "distance": 50.0, "_x": 1000.0, "_z": 2000.0},
    )
    assert r2["action"] == "goto"
    assert abs(r2["x"] - 1050.0) < 0.05
    assert abs(r2["z"] - 2000.0) < 0.05
    assert r2["seq"] > r1["seq"]


def test_drone_camera_sanitizes_and_unknown_action_stops(tmp_path):
    b, cmd, dcmd = _bridge(tmp_path)
    r = b.apply("drone", {"op": "camera", "mode": "flir"})
    assert r["action"] == "set_camera" and r["param"] == "thermal"
    r2 = b.apply("drone", {"op": "camera", "mode": "bogus"})
    assert r2["param"] == "day"
    b.apply("not_a_real_action", {})
    assert json.loads(cmd.read_text())["action"] == "stop"


def test_planner_allows_drone_and_reads_mission_goal(tmp_path):
    assert "drone" in ALLOWED_LLM_ACTIONS
    goal_file = tmp_path / "agent_goal.json"
    goal_file.write_text(json.dumps({"goal": "Fly the drone", "prompt": "Claim and scout"}))
    settings = SimpleNamespace(
        planner_api_key="",
        planner_base_url="http://127.0.0.1:9/v1",
        planner_model="test",
        agent_goal_file=str(goal_file),
    )
    planner = LivePlanner(settings)
    assert planner._mission_context() == {"goal": "Fly the drone", "prompt": "Claim and scout"}


def test_drone_goto_explicit_coords_and_distance_m_alias(tmp_path):
    b, _, _ = _bridge(tmp_path)
    r = b.apply("drone", {"op": "goto", "x": 500.0, "z": 600.0, "_x": 999.0, "_z": 999.0})
    assert r["x"] == 500.0 and r["z"] == 600.0
    r2 = b.apply(
        "drone",
        {"op": "goto", "heading_bearing": 0.0, "distance_m": 120.0, "_x": 100.0, "_z": 200.0},
    )
    assert abs(r2["x"] - 100.0) < 0.05 and abs(r2["z"] - 320.0) < 0.05


def test_drone_return_op_targets_ai_live_position(tmp_path):
    b, _, _ = _bridge(tmp_path)
    r = b.apply("drone", {"op": "return", "_x": 13100.0, "_z": 5020.0})
    assert r["action"] == "return_land"
    assert r["x"] == 13100.0 and r["z"] == 5020.0
    r2 = b.apply("drone", {"op": "return", "_x": 13100.0, "_z": 5020.0, "x": 13150.0, "z": 5050.0})
    assert r2["x"] == 13150.0 and r2["z"] == 5050.0


def test_supervisor_drone_mount_hold_sends_stop_on_rising_edge(tmp_path, monkeypatch):
    from dayz_ai_puppet.live import supervisor as sup_mod

    monkeypatch.setattr(sup_mod, "DRONE_MOUNT_HOLD_FLAG", str(tmp_path / "hold.flag"))
    flag = tmp_path / "hold.flag"
    sent = []

    fake = object.__new__(sup_mod.LiveRuntime)

    class B:
        def send(self, action, *a, **kw):
            sent.append(action)

    fake.bridge = B()
    fake._mount_hold_prev = False
    assert fake._drone_mount_hold() is False
    flag.write_text("1")
    assert fake._drone_mount_hold() is True
    assert sent == ["stop"]
    assert fake._drone_mount_hold() is True
    assert sent == ["stop"]
