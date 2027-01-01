"""U-FREEZE (md5 frame freeze detector, 180s, run-loop check, client-only restart)
and U-OSC (waypoint/travel commitment hysteresis) tests.

Mutation checks: a freeze detector reverted to builtin hash() or given a 0s
threshold must fail these tests (verified by mutation run).
"""

import hashlib
import inspect
import os
import time
from unittest.mock import patch

from dayz_ai_puppet.live import supervisor as sup
from dayz_ai_puppet.live.policy import SurvivalPolicy, WaypointDirector
from dayz_ai_puppet.live.supervisor import LiveRuntime
from dayz_ai_puppet.server.state_client import GameState

_FAZE_BYTES = b"\x01\x02\x03" * 64
_FAZE_MD5 = hashlib.md5(_FAZE_BYTES).hexdigest()


class _FakeImg:
    def resize(self, box):
        return self

    def tobytes(self):
        return _FAZE_BYTES


def _bare_runtime() -> LiveRuntime:
    return object.__new__(LiveRuntime)


# ---------------- U-FREEZE: detector semantics ----------------


def test_freeze_detector_uses_md5_hexsig_not_builtin_hash():
    rt = _bare_runtime()
    rt._grab_window_image = lambda wid, name: _FakeImg()
    t0 = 1000.0
    assert rt._client_is_frozen(1, t0) is False
    sig = rt._freeze_sig[0]
    # builtin hash() returns a salted int; md5 hexdigest is a stable 32-char
    # hex string. A hash()-reverted mutation fails here.
    assert isinstance(sig, str) and len(sig) == 32
    int(sig, 16)
    assert sig == _FAZE_MD5


def test_freeze_detector_threshold_is_180s_static():
    assert sup.FREEZE_STATIC_THRESHOLD_S == 180.0
    rt = _bare_runtime()
    rt._grab_window_image = lambda wid, name: _FakeImg()
    t0 = 5000.0
    rt._client_is_frozen(1, t0)  # first frame anchors
    # identical frame just under threshold: not frozen. A threshold-0 mutation
    # fires here and fails this test.
    assert rt._client_is_frozen(1, t0 + sup.FREEZE_STATIC_THRESHOLD_S - 1.0) is False
    assert rt._client_is_frozen(1, t0 + sup.FREEZE_STATIC_THRESHOLD_S + 1.0) is True


def test_freeze_detector_resets_on_frame_change():
    rt = _bare_runtime()
    state = {"n": 0}

    class Changing:
        def resize(self, box):
            return self

        def tobytes(self):
            state["n"] += 1
            if state["n"] <= 2:
                return bytes([state["n"]]) * 192  # two distinct frames
            return _FAZE_BYTES  # then static forever

    rt._grab_window_image = lambda wid, name: Changing()
    t0 = 100.0
    assert rt._client_is_frozen(1, t0) is False  # frame 1
    assert rt._client_is_frozen(1, t0 + 100) is False  # frame 2 re-anchors
    assert rt._client_is_frozen(1, t0 + 150) is False  # static, only 50s
    assert rt._client_is_frozen(1, t0 + 150 + 179) is False  # 179s < 180s
    assert rt._client_is_frozen(1, t0 + 150 + 181) is True


def test_run_loop_checks_freeze_and_restarts_only_game_client():
    assert "_check_frozen_while_playing" in inspect.getsource(LiveRuntime.run)

    rt = _bare_runtime()

    class WM:
        display = ":99"

        def find_dayz_window(self):
            return 4242

    rt.wm = WM()
    rt._last_freeze_check = 0.0
    events = []
    rt._audit = lambda rec: events.append(rec)
    restarted = []
    rt._restart_dayz_client = lambda: restarted.append(True)
    rt._grab_window_image = lambda wid, name: _FakeImg()

    with patch.object(sup, "DRONE_MOUNT_HOLD_FLAG", "/nonexistent-flag-xyz"):
        now = time.monotonic()
        rt._last_freeze_check = now - 100.0
        rt._freeze_sig = (_FAZE_MD5, now - sup.FREEZE_STATIC_THRESHOLD_S - 5)
        assert rt._check_frozen_while_playing() is True
        assert restarted == [True]
        assert rt._freeze_sig is None
        assert any(e["event"] == "client_frozen_restart_run_loop" for e in events)
        # throttled: immediate second call does nothing
        assert rt._check_frozen_while_playing() is False


def test_restart_dayz_client_targets_game_pids_and_uses_systemd_run():
    rt = _bare_runtime()
    rt.wm = type("WM", (), {"display": ":99"})()
    rt._audit = lambda rec: None
    killed = []
    popped = []

    with (
        patch.object(sup, "scan_pids_for_exe", lambda exe: [12345] if "DayZ_x64" in exe else []),
        patch.object(sup.os, "kill", lambda pid, sig: killed.append((pid, sig))),
        patch.object(sup.os, "listdir", lambda p=[""]: ["1"]),  # never touch real /proc
        patch.object(sup.time, "sleep", lambda s: None),
        patch.object(sup, "cleanup_stale_dayz_client_processes", lambda: None),
        patch.object(sup.subprocess, "Popen", lambda args, **kw: popped.append(args)),
    ):
        rt._restart_dayz_client()

    assert (12345, 15) in killed and (12345, 9) in killed  # SIGTERM then SIGKILL
    assert all(pid != os.getpid() for pid, _ in killed)  # puppet never killed
    assert len(popped) == 1
    cmd = popped[0]
    assert cmd[0] == "systemd-run" and "--user" in cmd and "--collect" in cmd
    assert any("dayz-client-watch" in c for c in cmd)
    assert cmd[-1].endswith("start-client.sh")


# ---------------- U-OSC: commitment hysteresis ----------------


class _LM:
    def __init__(self, name, x, z):
        self.name = name
        self.x = x
        self.z = z
        self.category = "city"


class _Nav:
    def __init__(self):
        self.landmarks = [_LM("Alpha", 1000.0, 0.0), _LM("Bravo", 0.0, 1000.0)]

    def distance(self, p, t):
        return ((p[0] - t[0]) ** 2 + (p[2] - t[2]) ** 2) ** 0.5

    def bearing(self, p, t):
        import math

        return math.degrees(math.atan2(t[0] - p[0], t[2] - p[2])) % 360.0


def test_waypoint_director_commits_until_arrival_block_or_timeout():
    wd = WaypointDirector(navigator=_Nav(), commit_min_s=90.0)
    assert wd.target_for((0.0, 0.0, 0.0), now=1000.0)[0] == "Alpha"
    # within commitment window: same target even though we moved
    assert wd.target_for((50.0, 0.0, 10.0), now=1030.0)[0] == "Alpha"
    # 2 consecutive blocked ticks: sustained counter-evidence releases commit
    wd.note_blocked(True)
    wd.note_blocked(True)
    assert wd.target_for((50.0, 0.0, 10.0), now=1031.0)[0] == "Bravo"
    # single blocked tick is NOT enough
    wd2 = WaypointDirector(navigator=_Nav(), commit_min_s=90.0)
    wd2.target_for((0.0, 0.0, 0.0), now=1000.0)
    wd2.note_blocked(True)
    assert wd2.target_for((0.0, 0.0, 0.0), now=1005.0)[0] == "Alpha"
    # commitment timeout also releases
    wd3 = WaypointDirector(navigator=_Nav(), commit_min_s=90.0)
    wd3.target_for((0.0, 0.0, 0.0), now=1000.0)
    assert wd3.target_for((0.0, 0.0, 0.0), now=1091.0)[0] == "Bravo"


def _travel_policy() -> SurvivalPolicy:
    p = SurvivalPolicy(planner_min_interval_s=10_000.0)
    p._last_llm_time = time.monotonic() + 10_000.0
    return p


def test_policy_travel_hysteresis_no_pingpong():
    p = _travel_policy()
    t = [time.monotonic()]
    gs = GameState(connected=True, health=100.0, move_remaining=0.0)
    with (
        patch("dayz_ai_puppet.live.policy.time.monotonic", side_effect=lambda: t[0]),
        patch.object(p, "_is_stuck", lambda g, n: False),
    ):
        d1 = p.step(gs, waypoint=(90.0, 500.0, "East"))
        assert d1.reason == "travel_East" and d1.action["params"]["heading_bearing"] == 90.0
        t[0] += 5.0
        # opposite waypoint within commitment window, no blocked evidence:
        # keep committed heading instead of reversing
        d2 = p.step(gs, waypoint=(270.0, 500.0, "West"))
        assert d2.reason.startswith("travel_committed_")
        assert d2.action["params"]["heading_bearing"] == 90.0
        # sustained counter-evidence (2+ consecutive blocked ticks): reverse
        p._counter_blocked = 2
        t[0] += 5.0
        d3 = p.step(gs, waypoint=(270.0, 500.0, "West"))
        assert d3.reason == "travel_West"
        assert d3.action["params"]["heading_bearing"] == 270.0
        # re-committed: another immediate reversal is held again
        p._counter_blocked = 0
        t[0] += 5.0
        d4 = p.step(gs, waypoint=(90.0, 500.0, "East"))
        assert d4.reason.startswith("travel_committed_")
        assert d4.action["params"]["heading_bearing"] == 270.0
        # commitment expiry allows reversal without block evidence
        t[0] += p.travel_commit_min_s + 1.0
        d5 = p.step(gs, waypoint=(90.0, 500.0, "East"))
        assert d5.reason == "travel_East"


def test_policy_counter_blocked_counts_consecutive_only():
    p = _travel_policy()
    t = [time.monotonic()]
    gs = GameState(
        connected=True,
        health=100.0,
        position=[100.0, 6.0, 100.0],
        move_remaining=0.0,
        last_action_result="move blocked by rock",
    )
    with patch("dayz_ai_puppet.live.policy.time.monotonic", side_effect=lambda: t[0]):
        p._is_stuck(gs, t[0])  # anchors, no count yet
        assert p._counter_blocked == 0
        t[0] += 2.0
        p._is_stuck(gs, t[0])
        assert p._counter_blocked == 1
        t[0] += 2.0
        p._is_stuck(gs, t[0])
        assert p._counter_blocked == 2
        gs.last_action_result = "moved fine"
        t[0] += 2.0
        p._is_stuck(gs, t[0])
        assert p._counter_blocked == 0
