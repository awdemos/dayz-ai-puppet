import json
import os
import time
from unittest.mock import MagicMock, patch

import pytest

from dayz_ai_puppet.config import Settings
from dayz_ai_puppet.curriculum import (
    CurriculumEngine,
    CurriculumStage,
    default_stages,
    load_curriculum_stages,
)
from dayz_ai_puppet.loop import DayZAILoop
from dayz_ai_puppet.server.state_client import GameState, ServerStateClient


class Clock:
    def __init__(self, start: float = 1000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def test_kill_stage_baselines_kills_and_respects_spawn_cooldown():
    clock = Clock()
    stage = CurriculumStage(
        id="kill2", kind="kill_zombies", goal="Kill two", target_count=2, spawn_zombie=True
    )
    eng = CurriculumEngine([stage], now_fn=clock)
    gs = GameState(zombies_killed=5, tracked_zombies_alive=0, position=(100, 10, 200))

    first = eng.evaluate(gs)
    assert first.command is not None and first.command["action"] == "spawn_zombie"
    assert first.skip_llm is True

    second = eng.evaluate(gs)
    assert second.command is None  # cooldown active

    clock.advance(21)
    gs.tracked_zombies_alive = 1
    third = eng.evaluate(gs)
    assert third.command is None  # zombie already tracked alive

    gs.zombies_killed = 6
    gs.tracked_zombies_alive = 0
    partial = eng.evaluate(gs)
    assert not partial.completed_all and "1/2 kills" in partial.progress_text

    gs.zombies_killed = 7
    done = eng.evaluate(gs)
    assert done.completed_all and done.completed_stage is stage
    assert done.completion_summary == "killed 2/2 zombies"


def test_auto_advance_within_tick_records_history_and_new_goal():
    clock = Clock()
    s1 = CurriculumStage(
        id="eq", kind="equip_weapon", goal="Equip melee", prompt="Use equip"
    )
    s2 = CurriculumStage(
        id="wait", kind="survive_time", goal="Hold position", duration_s=10.0
    )
    eng = CurriculumEngine([s1, s2], now_fn=clock)
    gs = GameState(hands_item="KitchenKnife")

    res = eng.evaluate(gs)
    assert res.completed_stage is s1 and not res.completed_all
    assert res.stage_label == "wait (2/2)" and res.goal == "Hold position"
    assert "Use equip" not in res.prompt and "0/10s" in res.progress_text

    clock.advance(4)
    assert not eng.evaluate(gs).completed_all
    clock.advance(7)
    assert eng.evaluate(gs).completed_all
    assert [h["id"] for h in eng.history] == ["eq", "wait"]
    assert eng.completed


def test_reach_point_and_progress_distance():
    clock = Clock()
    st = CurriculumStage(id="cp", kind="reach_point", goal="Reach", x=30, z=40, radius=10)
    eng = CurriculumEngine([st], now_fn=clock)
    gs = GameState(position=(0, 1, 0))

    r = eng.evaluate(gs)
    assert not r.completed_all and "50.0m from checkpoint" in r.progress_text
    gs.position = (26, 1, 37)
    assert eng.evaluate(gs).completed_all


def test_vitals_and_equip_item_types_and_validation(tmp_path):
    gs = GameState(water=500, energy=100, hands_item="HuntingKnife")
    st_w = CurriculumStage(id="hydrate", kind="vitals_min", goal="Drink", min_water=400)
    eng = CurriculumEngine([st_w])
    assert eng.evaluate(gs).completed_all

    st_item = CurriculumStage(
        id="axe", kind="equip_weapon", goal="Equip axe", item_types=("FirefighterAxe",)
    )
    eng2 = CurriculumEngine([st_item])
    assert not eng2.evaluate(GameState(hands_item="KitchenKnife")).completed_all
    assert eng2.evaluate(GameState(hands_item="FirefighterAxe")).completed_all

    with pytest.raises(ValueError):
        CurriculumStage(id="bad", kind="fly", goal="x")
    with pytest.raises(ValueError):
        CurriculumStage(id="bad", kind="reach_point", goal="x", radius=0)
    with pytest.raises(ValueError):
        CurriculumStage(id="bad", kind="vitals_min", goal="x")

    data = {"stages": [{"id": "a", "kind": "survive_time", "goal": "g", "duration_s": 3}]}
    p = tmp_path / "cur.json"
    p.write_text(json.dumps(data))
    loaded = load_curriculum_stages(str(p))
    assert len(loaded) == 1 and loaded[0].duration_s == 3
    p2 = tmp_path / "list.json"
    p2.write_text(json.dumps([{"id": "a", "kind": "survive_time", "goal": "g", "duration_s": 3}]))
    assert load_curriculum_stages(str(p2))[0].id == "a"
    assert len(default_stages()) == 1


def test_stuck_sidestep_triggers_and_alternates_direction():
    clock = Clock()
    st = CurriculumStage(id="far", kind="reach_point", goal="Far", x=10000, z=10000, radius=5)
    eng = CurriculumEngine([st], now_fn=clock)
    # direction (1,0,0) => atan2(1,0) = 90 deg heading
    gs = GameState(
        position=(0, 5, 0),
        direction=(1, 0, 0),
        last_action_result="move blocked by water",
    )

    assert eng.evaluate(gs, moved_m=0.0).command is None
    assert eng.evaluate(gs, moved_m=0.0).command is None
    third = eng.evaluate(gs, moved_m=0.0)
    assert third.command is not None and third.command["action"] == "move"
    assert third.command["heading_bearing"] == pytest.approx(180.0)

    eng.evaluate(gs, moved_m=0.0)
    eng.evaluate(gs, moved_m=0.0)
    fourth = eng.evaluate(gs, moved_m=0.0)
    assert fourth.command is not None and fourth.command["heading_bearing"] == pytest.approx(0.0)


def _make_curriculum_loop(tmp_path, stages, now_fn=None, extra_settings=None):
    cmd_file = tmp_path / "command.json"
    settings = Settings(
        kimi_api_key="test",
        tick_rate=0.1,
        reflex_enabled=False,
        curriculum_enabled=True,
        server_command_file=str(cmd_file),
        server_state_url="",
        server_state_file="",
        decision_log_file=str(tmp_path / "decisions.jsonl"),
        **(extra_settings or {}),
    )
    with patch("dayz_ai_puppet.loop.DayZAgent") as mock_agent:
        loop = DayZAILoop(settings)
        loop.agent = mock_agent.return_value
    loop.agent.has_planner.return_value = True
    loop.agent.decide.return_value = []
    loop.memory = MagicMock()
    loop.memory.get_relevant_lessons.return_value = []
    loop.reflexes = None
    loop._running = True
    clock = now_fn or Clock()
    loop.curriculum = CurriculumEngine(stages, now_fn=clock)
    loop.server = MagicMock()
    loop._clock = clock
    loop._cmd_file = cmd_file
    return loop


def test_loop_curriculum_command_tick_skips_llm_and_audits(tmp_path):
    stages = default_stages()
    loop = _make_curriculum_loop(tmp_path, stages)
    loop.server.get_state.return_value = GameState(
        health=100, zombies_killed=0, tracked_zombies_alive=0, position=(10, 5, 20)
    )

    loop.tick()
    cmd = json.loads(loop._cmd_file.read_text())
    assert cmd["action"] == "spawn_zombie" and 1 <= cmd["seq"] < 2_000_000_000
    loop.agent.decide.assert_not_called()

    audit = json.loads((tmp_path / "decisions.jsonl").read_text().splitlines()[-1])
    assert "curriculum_stage" in audit and "curriculum_progress" in audit


def test_loop_curriculum_advances_goal_and_records_success_memory(tmp_path):
    s1 = CurriculumStage(id="warmup", kind="survive_time", goal="Stage one goal", duration_s=5)
    s2 = CurriculumStage(
        id="point", kind="reach_point", goal="Stage two goal", x=0, z=0, radius=10
    )
    loop = _make_curriculum_loop(tmp_path, [s1, s2])
    gs = GameState(health=100, position=(500, 5, 500), zombies_killed=2)
    loop.server.get_state.return_value = gs

    loop.tick()
    first_state = loop.agent.decide.call_args.args[1]
    assert first_state["agent_goal"] == "Stage one goal"
    assert loop.curriculum._stage_start_kills == 2

    loop._clock.advance(6)
    loop.tick()
    second_state = loop.agent.decide.call_args.args[1]
    assert second_state["agent_goal"] == "Stage two goal"
    assert "point" in second_state["curriculum_stage"]
    assert loop.memory.record_success.call_count == 1
    assert loop.memory.record_success.call_args.args[0] == "curriculum"


def test_loop_curriculum_completed_all_stops_sets_not_running_and_skips_llm(tmp_path):
    s1 = CurriculumStage(id="warmup", kind="survive_time", goal="Wait", duration_s=5)
    loop = _make_curriculum_loop(tmp_path, [s1])
    loop.server.get_state.return_value = GameState(health=100, position=(10, 5, 10))

    loop.tick()
    assert loop._running is True
    loop.agent.decide.reset_mock()
    loop._clock.advance(6)
    loop.tick()

    assert loop._running is False
    assert loop.curriculum.completed
    cmd = json.loads(loop._cmd_file.read_text())
    assert cmd["action"] == "stop"
    loop.agent.decide.assert_not_called()

    loop.shutdown()
    loop.shutdown()
    assert loop.server.close.call_count == 1


def test_loop_reach_point_move_uses_checkpoint_bearing_not_global_nav_target(tmp_path):
    from dayz_ai_puppet.agent.actions import Action, ActionType

    s1 = CurriculumStage(id="cp", kind="reach_point", goal="Go", x=200, z=0, radius=5)
    loop = _make_curriculum_loop(
        tmp_path, [s1], extra_settings={"nav_target_name": "Tisy Military Base"}
    )
    # stage target at x=200, z=0 from (0,5,0) is due east (bearing 90)
    loop.server.get_state.return_value = GameState(
        health=100, position=(0, 5, 0), direction=(0, 0, 1)
    )
    loop.agent.decide.return_value = [
        Action(type=ActionType.MOVE, params={"forward": 1, "right": 0, "duration": 2})
    ]
    loop.tick()
    cmd = json.loads(loop._cmd_file.read_text())
    assert cmd["action"] == "move"
    assert cmd["heading_bearing"] == pytest.approx(90.0)


def test_dead_puppet_skips_llm_and_records_death_once(tmp_path):
    loop = _make_curriculum_loop(tmp_path, default_stages())
    loop.server.get_state.return_value = GameState(health=0, position=(50, 5, 60))

    loop.tick()
    loop.tick()
    loop.agent.decide.assert_not_called()
    assert loop.memory.record_death.call_count == 1


def test_stale_state_file_treated_as_disconnected(tmp_path):
    sf = tmp_path / "state.json"
    sf.write_text(json.dumps({"connected": 1, "health": 80}))
    old = time.time() - 120
    os.utime(sf, (old, old))

    stale_client = ServerStateClient(url="", fallback_file=str(sf), max_age_s=15)
    assert stale_client.get_state().connected is False

    now = time.time()
    os.utime(sf, (now, now))
    fresh_client = ServerStateClient(url="", fallback_file=str(sf), max_age_s=15)
    gs = fresh_client.get_state()
    assert gs.connected is True and gs.health == 80

    disabled_client = ServerStateClient(url="", fallback_file=str(sf), max_age_s=0)
    os.utime(sf, (old, old))
    assert disabled_client.get_state().connected is True


def test_planner_prompt_includes_curriculum_progress_line():
    from dayz_ai_puppet.agent.kimi import DayZAgent

    agent = DayZAgent(Settings(kimi_api_key="x", planner_base_url="http://192.168.2.9:8331/v1"))
    mock_client = MagicMock()
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message.content = '{"thought":"ok","action":"stop","params":{}}'
    mock_client.chat.completions.create.return_value = resp
    agent.text_client = mock_client

    agent.decide("", {
        "agent_goal": "Kill training zombie",
        "curriculum_stage": "kill1 (2/3)",
        "curriculum_progress": "0/1 kills this stage",
        "curriculum_target_bearing_deg": 45.0,
    }, [])
    user_msg = mock_client.chat.completions.create.call_args.kwargs["messages"][1]["content"]
    assert "kill1 (2/3)" in user_msg and "0/1 kills this stage" in user_msg
