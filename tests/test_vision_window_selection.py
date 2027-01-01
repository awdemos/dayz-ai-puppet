"""Regression tests for F2: window selection must never pick the launcher.

The puppet's vision used xdotool ``search --name DayZ`` (unanchored substring)
and accepted the last hit, so a lone "DayZ Launcher" window was captured and
fed to the planner as if it were gameplay. Selection now verifies every
candidate name and rejects launcher-named windows outright.
"""

from unittest.mock import patch

from dayz_ai_puppet.vision.capture import DayZVision


def _fake_run(names_by_id):
    def run(cmd, **kwargs):
        class R:
            stdout = ""

        r = R()
        if cmd[1] == "search":
            r.stdout = "\n".join(str(i) for i in names_by_id)
        elif cmd[1] == "getwindowname":
            r.stdout = names_by_id.get(int(cmd[2]), "")
        else:
            r.stdout = ""
        return r

    return run


def test_lone_launcher_window_is_rejected():
    vis = DayZVision(width=640, height=360, window_name="DayZ")
    with patch("dayz_ai_puppet.vision.capture._find_xdotool", return_value="xdotool"), \
            patch("dayz_ai_puppet.vision.capture.subprocess.run",
                  side_effect=_fake_run({67108878: "DayZ Launcher"})):
        assert vis._window_id() is None


def test_exact_name_wins_over_substring_match():
    vis = DayZVision(width=640, height=360, window_name="DayZ")
    names = {111: "DayZ Launcher", 222: "DayZ"}
    with patch("dayz_ai_puppet.vision.capture._find_xdotool", return_value="xdotool"), \
            patch("dayz_ai_puppet.vision.capture.subprocess.run",
                  side_effect=_fake_run(names)):
        assert vis._window_id() == 222


def test_game_window_chosen_when_launcher_absent():
    vis = DayZVision(width=640, height=360, window_name="DayZ")
    with patch("dayz_ai_puppet.vision.capture._find_xdotool", return_value="xdotool"), \
            patch("dayz_ai_puppet.vision.capture.subprocess.run",
                  side_effect=_fake_run({333: "DayZ 1.30"})):
        assert vis._window_id() == 333
