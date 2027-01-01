"""Vision wiring and goal-progress tracking for LivePlanner (fake vision callable)."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

from dayz_ai_puppet.config import Settings
from dayz_ai_puppet.live.planner import GoalProgress, LivePlanner
from dayz_ai_puppet.server.state_client import GameState

FAKE_IMG = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD fakepayload"


def _settings(tmp_path, **kw) -> Settings:
    return Settings(
        kimi_api_key="x",
        planner_base_url="http://127.0.0.1:9/v1",
        planner_model="text-model",
        vision_every_n_ticks=2,
        vision_base_url="http://127.0.0.1:8/v1",
        vision_model="vision-model",
        decision_log_file=str(tmp_path / "decisions.jsonl"),
        **kw,
    )


def _planner(tmp_path, capture=None) -> LivePlanner:
    calls = []

    def fake_capture() -> str:
        calls.append(1)
        return FAKE_IMG

    p = LivePlanner(_settings(tmp_path), vision_capture=capture or fake_capture)
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message.content = (
        '{"thought":"go","action":"move","params":{"forward":1,"duration":3,"heading_bearing":90}}'
    )
    p.client = MagicMock()
    p.client.chat.completions.create.return_value = resp
    p.vision_client = MagicMock()
    p.vision_client.chat.completions.create.return_value = resp
    p._capture_calls = calls
    return p


def test_vision_every_n_ticks_attaches_image():
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        p = _planner(Path(td))
        gs = GameState()
        p.decide(gs)  # tick 1: no vision
        assert not p._capture_calls
        text_msg = p.client.chat.completions.create.call_args.kwargs["messages"][1]["content"]
        assert isinstance(text_msg, str)
        p.decide(gs)  # tick 2: vision due
        assert len(p._capture_calls) == 1
        kwargs = p.vision_client.chat.completions.create.call_args.kwargs
        assert kwargs["model"] == "vision-model"
        content = kwargs["messages"][1]["content"]
        assert isinstance(content, list)
        assert content[1]["type"] == "image_url"
        assert content[1]["image_url"]["url"] == FAKE_IMG
        p.decide(gs)  # tick 3: no vision
        assert len(p._capture_calls) == 1


def test_vision_failure_falls_back_to_text():
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        p = _planner(Path(td))
        p.vision_client.chat.completions.create.side_effect = RuntimeError("vision down")
        d = p.decide(GameState())  # tick 1 text
        d = p.decide(GameState())  # tick 2 vision fails -> text fallback
        assert d["action"] == "move"
        assert p.client.chat.completions.create.call_count == 2


def test_vision_disabled_by_zero():
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        p = _planner(Path(td))
        p.vision_every_n_ticks = 0
        for _ in range(4):
            p.decide(GameState())
        assert not p._capture_calls
        assert p.vision_client.chat.completions.create.call_count == 0


def test_capture_blank_frame_skips_vision_call():
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        p = _planner(Path(td), capture=lambda: "")
        p.decide(GameState())
        p.decide(GameState())  # vision due but blank frame
        assert p.vision_client.chat.completions.create.call_count == 0


def test_decisions_log_records_progress_and_vision(tmp_path):
    p = _planner(tmp_path)
    p.decide(GameState())
    p.decide(GameState())  # vision tick
    lines = (tmp_path / "decisions.jsonl").read_text().strip().splitlines()
    assert len(lines) == 2
    rec2 = json.loads(lines[1])
    assert rec2["source"] == "live_planner"
    assert rec2["vision"]["model"] == "vision-model"
    assert rec2["vision"]["bytes_b64"] == len(FAKE_IMG)
    assert rec2["goal_progress"]["stage"] == "water"
    rec1 = json.loads(lines[0])
    assert rec1["vision"] is None


def test_goal_progress_stages_and_counters():
    gp = GoalProgress()
    gs = GameState(water=400.0, energy=100.0)
    assert gp.update(gs)["stage"] == "food"
    gs.energy = 400.0
    assert gp.update(gs)["stage"] == "shelter"
    gs.time_of_day = "night"
    gs.health = 80.0
    snap = gp.update(gs)
    assert snap["stage"] == "done"
    assert snap["night_ticks"] == 1
    gs.nearby_entities = [{"type": "zombie", "distance": 12.0}]
    snap = gp.update(gs)
    assert snap["night_zombie_near"] == 1
    gp.note_action("heal")
    gp.note_action("heal")
    assert gp.to_dict()["heals"] == 2


def test_progress_heal_counted_on_heal_action(tmp_path):
    p = _planner(tmp_path)
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message.content = '{"thought":"hurt","action":"heal","params":{}}'
    p.client.chat.completions.create.return_value = resp
    p.vision_client.chat.completions.create.return_value = resp
    p.decide(GameState())
    assert p.progress.to_dict()["heals"] == 1
    rec = json.loads((tmp_path / "decisions.jsonl").read_text().strip().splitlines()[-1])
    assert rec["goal_progress"]["heals"] == 1
