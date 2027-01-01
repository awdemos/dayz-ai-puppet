"""Self-healing runtime: keeps server, client, survival brain, and voice loop running."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import logging
import math
import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from dayz_ai_puppet.live.admin import AdminServer, synth_test_player_wav
from dayz_ai_puppet.live.bridge import ServerBridge
from dayz_ai_puppet.live.dialogue import DialogueManager
from dayz_ai_puppet.live.planner import LivePlanner
from dayz_ai_puppet.live.policy import SurvivalPolicy, WaypointDirector
from dayz_ai_puppet.live.ptt import UInputDevice, WindowManager
from dayz_ai_puppet.live.voice import VoiceSystem
from dayz_ai_puppet.memory.experience import ExperienceMemory
from dayz_ai_puppet.navigation.gps import GPSNavigator

DRONE_MOUNT_HOLD_FLAG = "/var/home/a/dayz-server/profiles/DayZAIPuppet/drone_mount_hold.flag"

log = logging.getLogger(__name__)

SERVER_DIR = Path("/var/home/a/dayz-server")
PROFILE_DIR = SERVER_DIR / "profiles" / "DayZAIPuppet"

# A captured client frame is considered static (frozen) only after this many
# seconds of an identical md5. 180s tolerates legit static scenes (menus,
# loading screens) while still catching a hung render loop.
FREEZE_STATIC_THRESHOLD_S = 180.0


def _read_cmdline(pid: int) -> str:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ""
    return " ".join(x.decode("utf-8", errors="replace") for x in raw.split(b"\0") if x)


def argv_has_exe(argv: list[str], exe_name: str) -> bool:
    for tok in argv:
        base = os.path.basename(tok.replace("\\", "/"))
        if base == exe_name:
            return True
    return False


def scan_pids_for_exe(exe_name: str, exclude_self: bool = True) -> list[int]:
    self_pid = os.getpid()
    out: list[int] = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        if exclude_self and pid == self_pid:
            continue
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
            comm = Path(f"/proc/{pid}/comm").read_text().strip()
            if comm in ("bash", "sh", "grep", "awk"):
                continue
            argv = [x.decode("utf-8", errors="replace") for x in raw.split(b"\0") if x]
            if argv_has_exe(argv, exe_name):
                out.append(pid)
        except OSError:
            continue
    return out


def scan_server_pids() -> list[int]:
    out = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            comm = Path(f"/proc/{entry}/comm").read_text().strip()
            raw = Path(f"/proc/{entry}/cmdline").read_bytes()
            argv = [x.decode("utf-8", errors="replace") for x in raw.split(b"\0") if x]
            if comm == "enfMain" and argv and argv[0].endswith("DayZServer"):
                out.append(int(entry))
        except OSError:
            continue
    return out


def pids_with_open_file(target: Path) -> set[int]:
    target_str = str(target)
    holders: set[int] = set()
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        fd_dir = f"/proc/{entry}/fd"
        try:
            for fd in os.listdir(fd_dir):
                try:
                    if os.readlink(f"{fd_dir}/{fd}") == target_str:
                        holders.add(int(entry))
                        break
                except OSError:
                    continue
        except OSError:
            continue
    return holders


def cleanup_stale_dayz_client_processes() -> None:
    prefix_token = "compatdata/221100"
    wine_names = {
        "wineserver",
        "services.exe",
        "winedevice.exe",
        "explorer.exe",
        "rpcss.exe",
        "tabtip.exe",
        "plugplay.exe",
        "svchost.exe",
        "conhost.exe",
        "DayZ_BE.exe",
        "DayZLauncher.exe",
        "DayZ_x64.exe",
    }
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == os.getpid():
            continue
        try:
            comm = Path(f"/proc/{pid}/comm").read_text().strip()
            if comm in ("python", "python3", "steam", "bash", "sh"):
                continue
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
            argv = [x.decode("utf-8", errors="replace") for x in raw.split(b"\0") if x]
            if not argv:
                continue
            bases = {os.path.basename(a.replace("\\", "/")) for a in argv}
            joined = " ".join(argv)
            env_raw = Path(f"/proc/{pid}/environ").read_bytes().decode("utf-8", errors="replace")
            in_prefix = prefix_token in env_raw or prefix_token in joined
            if comm in wine_names or (bases & wine_names) or ("wineserver" in comm and in_prefix):
                if in_prefix or (bases & {"DayZ_BE.exe", "DayZLauncher.exe", "DayZ_x64.exe"}):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass
                continue
            if "SteamLaunch" in joined and "AppId=221100" in joined:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        except OSError:
            continue

    lock_path = Path(
        "/var/home/a/.var/app/com.valvesoftware.Steam/.var/app/com.valvesoftware.Steam/"
        ".local/share/Steam/steamapps/compatdata/221100/pfx/drive_c/users/steamuser/"
        "AppData/Local/DayZ/DataCache/cache_lock"
    )
    try:
        if lock_path.exists() and not pids_with_open_file(lock_path):
            lock_path.unlink(missing_ok=True)
    except OSError:
        pass


class LiveRuntime:
    def __init__(self, settings: Any, duration_s: float = 0.0) -> None:
        self.settings = settings
        self.duration_s = duration_s
        self._running = True
        self._stop_event = __import__("threading").Event()
        cmd_file = settings.server_command_file or str(PROFILE_DIR / "command.json")
        state_file = settings.server_state_file or str(PROFILE_DIR / "state.json")
        self.bridge = ServerBridge(
            cmd_file, state_file, max_state_age_s=settings.server_state_max_age_s
        )
        self.wm = WindowManager(os.environ.get("DISPLAY", ":1"))
        self.input_dev: UInputDevice | None = None
        self.navigator = GPSNavigator()
        self.waypoints = WaypointDirector(self.navigator)
        self.policy = SurvivalPolicy(settings.planner_min_interval_s)
        self.planner = LivePlanner(settings)
        self._planner_exec = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="live-planner"
        )
        self._llm_future: concurrent.futures.Future | None = None
        self.memory = ExperienceMemory(path=str(PROFILE_DIR / "experience_memory.json"))
        self.voice: VoiceSystem | None = None
        self.dialogue: DialogueManager | None = None
        self.status_path = Path(settings.live_status_file)
        if not self.status_path.is_absolute():
            self.status_path = Path("/var/home/a/code/dayz-ai-puppet") / self.status_path
        self.audit_path = PROFILE_DIR / "live_runtime.jsonl"
        self.last_llm_action: dict[str, Any] = {}
        self.last_policy_reason = ""
        self._placed_window = False
        self._last_mic_route = 0.0
        self._last_greet_ts = 0.0
        self._last_dead_attempt = 0.0
        self.admin: AdminServer | None = None
        self._last_status: dict[str, Any] = {}

    def _audit(self, rec: dict[str, Any]) -> None:
        try:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            with self.audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def build_status(self) -> dict[str, Any]:
        gs = getattr(self, "_current_gs", None)
        st: dict[str, Any] = {
            "ts": round(time.time(), 3),
            "mode": getattr(self, "_last_mode", ""),
            "running": self._running,
            "voice_enabled": bool(self.settings.voice_enabled),
            "last_policy_reason": self.last_policy_reason,
            "last_llm_action": self.last_llm_action,
        }
        if gs is not None:
            st.update(
                {
                    "connected": gs.connected,
                    "health": round(float(gs.health), 1),
                    "energy": round(float(gs.energy), 1),
                    "water": round(float(gs.water), 1),
                    "position": [round(float(v), 1) for v in gs.position],
                    "hands_item": gs.hands_item,
                    "zombies_killed": gs.zombies_killed,
                    "move_remaining": round(float(gs.move_remaining), 2),
                    "last_action_result": gs.last_action_result,
                }
            )
        if self.voice is not None:
            st["voice"] = {
                "ready": self.voice.ready.is_set(),
                "mic_routed": self.voice.mic_routed,
                "speaking": self.voice.is_speaking.is_set(),
                "speak_count": self.voice.speak_count,
                "stt_count": self.voice.stt_count,
                "last_spoken": self.voice.last_spoken,
                "last_heard": self.voice.last_heard,
                "errors": self.voice.error_log[-5:],
            }
        return st

    def _write_status(self, gs: Any = None, mode: str = "") -> None:
        if gs is not None:
            self._current_gs = gs
        self._last_mode = mode
        st = self.build_status()
        try:
            self.status_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.status_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(st, indent=2, ensure_ascii=False))
            tmp.replace(self.status_path)
        except Exception as exc:
            log.debug("status write failed: %s", exc)

    def _server_ready(self) -> bool:
        state_path = Path(self.bridge.state_client.fallback_file)
        if state_path.exists() and time.time() - state_path.stat().st_mtime < 20.0:
            return True
        rpts = sorted(
            (SERVER_DIR / "profiles").glob("DayZServer_*.RPT"), key=lambda p: p.stat().st_mtime
        )
        if rpts and time.time() - rpts[-1].stat().st_mtime < 300.0:
            try:
                tail = rpts[-1].read_bytes()[-120000:].decode("utf-8", errors="replace")
                if "Player connect enabled" in tail:
                    return True
            except OSError:
                pass
        return False

    def ensure_server(self) -> None:
        if scan_server_pids():
            deadline = time.time() + 90
            while time.time() < deadline and self._running:
                if self._server_ready():
                    return
                self._stop_event.wait(2.0)
        log.info("Starting local DayZServer via dayz-ai-server.service")
        subprocess.run(["systemctl", "--user", "start", "dayz-ai-server.service"], timeout=30)
        deadline = time.time() + 180
        while time.time() < deadline and self._running:
            if scan_server_pids() and self._server_ready():
                log.info("DayZServer ready for client login")
                return
            self._stop_event.wait(3.0)

    def ensure_client(self) -> bool:
        gs = self.bridge.get_state()
        if gs.connected and gs.health > 0:
            if not self._placed_window:
                self.wm.place_and_focus()
                self._placed_window = True
            return True

        self._write_status(gs, mode="reconnecting_client")
        started = time.time()
        last_play_click = 0.0
        last_launch_ts = 0.0
        last_menu_click = 0.0
        live_game_first_seen = 0.0

        def _launch_client_unit() -> None:
            unit = f"dayz-client-launch-{int(time.time())}.service"
            subprocess.run(
                [
                    "systemctl",
                    "--user",
                    "reset-failed",
                    unit,
                ],
                capture_output=True,
                timeout=5,
            )
            subprocess.Popen(
                [
                    "systemd-run",
                    "--user",
                    f"--unit={unit}",
                    "--collect",
                    f"--setenv=DISPLAY={self.wm.display}",
                    "--setenv=WAYLAND_DISPLAY=",
                    str(SERVER_DIR / "start-client.sh"),
                ],
                cwd=str(SERVER_DIR),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )

        server_check_counter = 0
        while time.time() - started < 320.0 and self._running and not self._stop_event.is_set():
            self._write_status(self.bridge.get_state(), mode="reconnecting_client")
            self._stop_event.wait(4.0)
            server_check_counter += 1
            if server_check_counter >= 4:
                server_check_counter = 0
                if not scan_server_pids():
                    log.warning("Server exited during client connect; restarting server")
                    return False

            gs = self.bridge.get_state()
            self._current_gs = gs
            self._last_mode = "reconnecting_client"
            if gs.connected and gs.health > 0:
                self.wm.place_and_focus()
                self._placed_window = True
                log.info("Client connected and bound (pos=%s)", gs.position)
                self._write_status(gs, mode="connected")
                return True

            now = time.monotonic()
            live_game = scan_pids_for_exe("DayZ_x64.exe")
            launcher_pids = scan_pids_for_exe("DayZLauncher.exe")
            lw = self.wm.find_launcher_window()

            if live_game:
                wid = self.wm.find_dayz_window()
                if (
                    wid is not None
                    and not Path(DRONE_MOUNT_HOLD_FLAG).exists()
                    and self._client_is_frozen(wid, time.monotonic())
                ):
                    log.warning("Frozen DayZ client frame detected; restarting client cleanly")
                    self._audit({"ts": round(time.time(), 3), "event": "client_frozen_restart"})
                    self._restart_dayz_client()
                    self._freeze_sig = None
                    self._placed_window = False
                    live_game_first_seen = 0.0
                    last_launch_ts = 0.0
                    continue
                if wid is not None and time.monotonic() - last_menu_click > 12.0:
                    self._placed_window = False
                    action_taken = self._recover_main_menu(wid)
                    if action_taken != "none":
                        last_menu_click = time.monotonic()
                        self._audit(
                            {
                                "ts": round(time.time(), 3),
                                "event": f"main_menu_{action_taken}_click",
                            }
                        )
                if live_game_first_seen == 0.0:
                    live_game_first_seen = time.monotonic()
                elif time.monotonic() - live_game_first_seen > 240.0:
                    log.warning("Client running >240s without server bind; restarting client")
                    cleanup_stale_dayz_client_processes()
                    live_game_first_seen = 0.0
                    last_launch_ts = time.monotonic()
                    continue
            else:
                live_game_first_seen = 0.0

            if not live_game and not launcher_pids and time.monotonic() - last_launch_ts > 25.0:
                cleanup_stale_dayz_client_processes()
                self._stop_event.wait(2.0)
                _launch_client_unit()
                last_launch_ts = time.monotonic()
                last_play_click = time.monotonic()
                self._audit({"ts": round(time.time(), 3), "event": "client_launch"})
                continue

            if (
                not live_game
                and lw is not None
                and now - last_play_click > 20.0
                and time.time() - started > 15.0
            ):
                self.wm.focus_window_id(lw)
                time.sleep(0.4)
                rx, ry = self._find_play_button(lw)
                self.wm.click_in_window(lw, rx, ry)
                time.sleep(0.5)
                self.wm.click_in_window(lw, rx, ry)
                last_play_click = time.monotonic()
                self._audit(
                    {
                        "ts": round(time.time(), 3),
                        "event": "launcher_play_doubleclick",
                        "rx": rx,
                        "ry": ry,
                    }
                )
        return False

    def _find_play_button(self, lw: int) -> tuple[int, int]:
        w, h = self.wm.window_size(lw)
        fallback = (int(w * 0.11), int(h * 0.92))
        shot = self.voice.work_dir / "launcher.png" if self.voice else None
        if shot is None:
            return fallback
        try:
            from PIL import Image

            r = subprocess.run(
                ["/usr/bin/import", "-display", self.wm.display, "-window", str(lw), str(shot)],
                capture_output=True,
                timeout=15,
                env=dict(os.environ, DISPLAY=self.wm.display),
            )
            if r.returncode != 0 or not shot.exists():
                return fallback
            im = Image.open(shot).convert("RGB")
            w, h = im.size
            pts: list[tuple[int, int]] = []
            step = 2
            for y in range(int(h * 0.65), h, step):
                for x in range(0, int(w * 0.6), step):
                    rr, gg, bb = im.getpixel((x, y))
                    if rr > 170 and gg < 80 and bb < 80 and rr - max(gg, bb) > 100:
                        pts.append((x, y))
            if len(pts) < 25:
                return fallback
            cx = int(sorted(p[0] for p in pts)[len(pts) // 2])
            cy = int(sorted(p[1] for p in pts)[len(pts) // 2])
            if 0 < cx < w and 0 < cy < h:
                return cx, cy
        except Exception as exc:
            log.debug("play button detection fallback: %s", exc)
        return fallback

    def _client_is_frozen(self, wid: int, now: float) -> bool:
        """True when the captured client frame is byte-identical for >= 180s.

        Uses md5 of the downscaled frame (stable across processes/restarts,
        unlike builtin hash() which is salted per interpreter) so the freeze
        signal survives supervisor restarts and is comparable deterministically.
        """
        im = self._grab_window_image(wid, "freeze-check.png")
        if im is None:
            return False
        sig = hashlib.md5(im.resize((64, 36)).tobytes()).hexdigest()
        prev = getattr(self, "_freeze_sig", None)
        if prev is None or prev[0] != sig:
            self._freeze_sig = (sig, now)
            return False
        return now - prev[1] >= FREEZE_STATIC_THRESHOLD_S

    def _restart_dayz_client(self) -> None:
        """Restart ONLY the DayZ game client (Proton/steam tree), never the puppet.

        The puppet python runs under dayz-ai-puppet.service and must stay up.
        The game client is the Steam/Proton process tree for AppId 221100: find
        it via ps-equivalent /proc scan, PID-targeted kill, then relaunch exactly
        as dayz-client-watch did (systemd-run --user --collect on start-client.sh).
        """
        pids = scan_pids_for_exe("DayZ_x64.exe") + scan_pids_for_exe("DayZLauncher.exe")
        pids += [
            int(e)
            for e in os.listdir("/proc")
            if e.isdigit()
            and (
                Path(f"/proc/{e}/comm").read_text(errors="ignore").strip()
                if Path(f"/proc/{e}/comm").exists()
                else ""
            )
            in ("steam", "proton", "wineserver")
            and "221100" in _read_cmdline(e)
        ]
        for pid in sorted(set(pids)):
            if pid == os.getpid():
                continue
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        time.sleep(3.0)
        for pid in sorted(set(pids)):
            if pid == os.getpid():
                continue
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        cleanup_stale_dayz_client_processes()
        unit = f"dayz-client-watch-{int(time.time())}.service"
        subprocess.Popen(
            [
                "systemd-run",
                "--user",
                f"--unit={unit}",
                "--collect",
                f"--setenv=DISPLAY={self.wm.display}",
                "--setenv=WAYLAND_DISPLAY=",
                str(SERVER_DIR / "start-client.sh"),
            ],
            cwd=str(SERVER_DIR),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self._audit({"ts": round(time.time(), 3), "event": "dayz_client_restart_watch"})

    def _grab_window_image(self, wid: int, name: str) -> Any:
        from PIL import Image

        shot = self.voice.work_dir / name if self.voice else Path(f"/tmp/{name}")
        r = subprocess.run(
            ["/usr/bin/import", "-display", self.wm.display, "-window", str(wid), str(shot)],
            capture_output=True,
            timeout=15,
            env=dict(os.environ, DISPLAY=self.wm.display),
        )
        if r.returncode != 0 or not shot.exists():
            return None
        return Image.open(shot).convert("RGB")

    def _recover_main_menu(self, wid: int) -> str:
        im = self._grab_window_image(wid, "menu-check.png")
        if im is None:
            return "none"
        w, h = im.size
        red_ok: list[tuple[int, int]] = []
        for y in range(int(h * 0.45), int(h * 0.65), 3):
            for x in range(int(w * 0.32), int(w * 0.68), 3):
                rr, gg, bb = im.getpixel((x, y))
                if rr > 170 and gg < 70 and bb < 70 and rr - max(gg, bb) > 110:
                    red_ok.append((x, y))
        self.wm.focus_window_id(wid)
        time.sleep(0.3)
        if len(red_ok) >= 20:
            cx = sorted(p[0] for p in red_ok)[len(red_ok) // 2]
            cy = sorted(p[1] for p in red_ok)[len(red_ok) // 2]
            self.wm.click_held_in_window(wid, cx, cy, 0.18)
            time.sleep(1.0)
            return "ok"

        bright_play = 0
        for y in range(int(h * 0.81), int(h * 0.86), 2):
            for x in range(int(w * 0.78), int(w * 0.88), 2):
                rr, gg, bb = im.getpixel((x, y))
                if rr > 140 and gg > 140 and bb > 140 and max(rr, gg, bb) - min(rr, gg, bb) < 25:
                    bright_play += 1
        if bright_play >= 25:
            self.wm.click_held_in_window(wid, int(w * 0.83), int(h * 0.84), 0.18)
            time.sleep(1.0)
            return "play"
        return "none"

    def _handle_dead(self, gs: Any) -> None:
        """Respawn via keyboard: X11 XTEST Return+Space reaches the game; mouse clicks do not.

        Verified live 2026-12-31: press('Return') then press('space') via the X11 driver
        respawned the puppet (health 0 -> 99.4). Mouse clicks at the respawn UI stack do
        not reach the game through uinput/XTEST, so we never rely on them here.
        """
        now = time.monotonic()
        if not hasattr(self, "_dead_first_seen") or self._dead_first_seen == 0.0:
            self._dead_first_seen = now
        if now - self._dead_first_seen < 5.0:
            return
        if now - self._last_dead_attempt < 9.0:
            return
        self._last_dead_attempt = now
        wid = self.wm.find_dayz_window()
        if wid is None:
            return
        self.wm.focus_window_id(wid)
        time.sleep(0.2)
        # Dismiss any blocking overlay first, then confirm respawn with Return, then Space.
        self.wm.press_key_held("Escape", 0.2)
        time.sleep(0.5)
        self.wm.press_key_held("Return", 0.2)
        time.sleep(0.6)
        self.wm.press_key_held("space", 0.2)
        self._audit({"ts": round(time.time(), 3), "event": "dead_respawn_keys"})
        # Verify respawn took: health > 0 within 120s of first death detection.
        self._verify_respawn(gs)

    def _verify_respawn(self, gs: Any) -> None:
        """Poll bridge state until health > 0; restart client cleanly if respawn stalls."""
        deadline = time.monotonic() + 120.0
        while time.monotonic() < deadline and self._running:
            fresh = self.bridge.get_state()
            if fresh.connected and fresh.health > 0:
                self._dead_first_seen = 0.0
                self._audit(
                    {
                        "ts": round(time.time(), 3),
                        "event": "respawn_confirmed",
                        "health": round(float(fresh.health), 1),
                    }
                )
                return
            self._stop_event.wait(3.0)
        # Respawn stalled: clean client restart (same path as freeze recovery).
        log.warning("Respawn not confirmed within 120s; restarting client cleanly")
        self._audit({"ts": round(time.time(), 3), "event": "respawn_stalled_restart"})
        cleanup_stale_dayz_client_processes()
        self._freeze_sig = None
        self._dead_first_seen = 0.0

    def _on_speech_start(self) -> None:
        try:
            self.bridge.send("stop")
        except Exception:
            pass

    def _on_speech(self, text: str, priority: bool = True) -> None:
        log.info("Player voice heard (priority=%s): %s", priority, text)
        if self.dialogue is not None:
            self.dialogue.enqueue_heard(text, priority=priority)

    def _check_frozen_while_playing(self) -> bool:
        """Freeze check in the main run() loop (connected/playing state).

        Throttled to one capture per 15s; on fire, restart ONLY the game client
        process tree (puppet python under dayz-ai-puppet.service keeps running).
        Returns True if a restart was triggered.
        """
        now = time.monotonic()
        if now - getattr(self, "_last_freeze_check", 0.0) < 15.0:
            return False
        self._last_freeze_check = now
        wid = self.wm.find_dayz_window()
        if wid is None or Path(DRONE_MOUNT_HOLD_FLAG).exists():
            return False
        if not self._client_is_frozen(wid, now):
            return False
        log.warning("Frozen client frame during play; restarting DayZ client only")
        self._audit({"ts": round(time.time(), 3), "event": "client_frozen_restart_run_loop"})
        self._restart_dayz_client()
        self._freeze_sig = None
        self._placed_window = False
        return True

    def run(self) -> None:
        if self.settings.voice_input_mode != "xtest":
            self.input_dev = UInputDevice(
                [15, 28, 57, self.settings.voice_ptt_code], display=":1", warmup_s=3.0
            )
            self.input_dev.open()

        if self.settings.voice_enabled:
            self.voice = VoiceSystem(
                self.settings,
                on_speech=self._on_speech,
                on_speech_start=None,
            )
            self.voice.ptt = self.input_dev
            self.voice.start_background(listen=True)
            self.dialogue = DialogueManager(
                self.planner,
                self.voice,
                self.bridge.get_state,
                cooldown_s=self.settings.voice_cooldown_s,
            )
            self.dialogue.start()

        def _test_player(text: str) -> bool:
            if self.voice is None:
                return False
            test_voice = "/var/home/a/.cache/meridian-tts-voices/en_US-joe-medium.onnx"
            wav_path = synth_test_player_wav(text, test_voice, self.voice.work_dir)
            return self.voice.inject_wav_file(wav_path)

        self.admin = AdminServer(
            self.settings.admin_port,
            self.build_status,
            lambda txt: self.dialogue.enqueue_say(txt) if self.dialogue else None,
            lambda prm: self.dialogue.enqueue_greeting(prm) if self.dialogue else None,
            _test_player,
        )
        try:
            self.admin.start()
        except Exception as exc:
            log.warning("admin server start failed: %s", exc)
            self.admin = None

        started_wall = time.time()
        try:
            self.ensure_server()
            self.ensure_client()
            while self._running and not self._stop_event.is_set():
                if self.duration_s > 0 and time.time() - started_wall >= self.duration_s:
                    break
                loop_t0 = time.monotonic()
                gs = self.bridge.get_state()
                if gs.connected and gs.health > 0:
                    self._dead_first_seen = 0.0
                if not gs.connected:
                    self._dead_first_seen = 0.0
                    self.ensure_server()
                    self.ensure_client()
                    continue

                if gs.health <= 0:
                    self._handle_dead(gs)
                    self._write_status(gs, mode="dead_waiting_respawn")
                    self._stop_event.wait(2.0)
                    continue

                if self._check_frozen_while_playing():
                    self._write_status(gs, mode="client_frozen_restart")
                    self.ensure_client()
                    continue

                self._last_mic_route_check(gs)
                pos = gs.position
                res_txt = str(getattr(gs, "last_action_result", "") or "").lower()
                self.waypoints.note_blocked(
                    "blocked" in res_txt or "collid" in res_txt or "partial" in res_txt
                )
                wname, wx, wz, wbearing, wdist = self.waypoints.target_for(pos)
                wp = (wbearing, wdist, wname)

                speaking = self.voice.is_speaking.is_set() if self.voice else False
                dec = self.policy.step(gs, speaking=False, waypoint=wp)
                self.last_policy_reason = dec.reason

                if (
                    dec.social_player
                    and self.settings.voice_enabled
                    and self.voice
                    and self.voice.ready.is_set()
                ):
                    if (
                        time.monotonic() - self._last_greet_ts > 90.0
                        and time.time() - started_wall > 25.0
                    ):
                        self._last_greet_ts = time.monotonic()
                        d = float(dec.social_player.get("distance", 10))
                        note = (
                            f"A survivor player is standing about {d:.0f} meters away from you. "
                            "Greet them briefly over voice chat and say what you are up to."
                        )
                        if self.dialogue is not None:
                            self.dialogue.enqueue_greeting(note)

                if dec.ask_llm and self._llm_future is None:
                    lessons = []
                    if pos != (0.0, 0.0, 0.0):
                        lessons = [
                            lesson.summary
                            for lesson in self.memory.get_relevant_lessons(pos, limit=3)
                        ]
                    extra = {
                        "waypoint_name": wname,
                        "waypoint_distance_m": round(wdist, 0),
                        "waypoint_bearing_deg": round(wbearing, 0),
                        "drone": self._drone_planner_context(pos),
                    }
                    self._llm_future = self._planner_exec.submit(
                        self.planner.decide, gs, extra=extra, lessons=lessons
                    )

                mode_written = ""
                mount_hold = self._drone_mount_hold()
                if dec.action is not None and not (
                    mount_hold
                    and dec.action.get("action")
                    in ("move", "look", "run", "stance", "loot", "drop")
                ):
                    self.bridge.apply_dict(dec.action)
                    self._audit(
                        {
                            "ts": round(time.time(), 3),
                            "source": "policy",
                            "reason": dec.reason,
                            "action": dec.action,
                            "pos": [round(v, 1) for v in pos],
                        }
                    )
                    mode_written = f"action:{dec.action.get('action')}"

                if self._llm_future is not None and self._llm_future.done():
                    fut = self._llm_future
                    self._llm_future = None
                    try:
                        act = fut.result()
                    except Exception as exc:
                        log.warning("async planner failed: %s", exc)
                        act = {}
                    if isinstance(act, dict) and act.get("action"):
                        is_move = act.get("action") == "move"
                        if is_move and "heading_bearing" not in (act.get("params") or {}):
                            act.setdefault("params", {})["heading_bearing"] = round(wbearing, 1)
                        stale_move = (is_move or act.get("action") == "loot") and (
                            dec.action is not None or speaking
                        )
                        self.last_llm_action = act
                        llm_blocked = mount_hold and act.get("action") in (
                            "move",
                            "look",
                            "run",
                            "loot",
                            "drop",
                        )
                        if not stale_move and not llm_blocked:
                            if act.get("action") == "drone":
                                dp = dict(act.get("params") or {})
                                dp["_x"] = pos[0]
                                dp["_z"] = pos[2]
                                dp["_dx"] = gs.direction[0]
                                dp["_dz"] = gs.direction[2]
                                act = {"action": "drone", "params": dp}
                            self.bridge.apply_dict(act)
                            self._audit(
                                {
                                    "ts": round(time.time(), 3),
                                    "source": "llm",
                                    "action": act,
                                    "pos": [round(v, 1) for v in pos],
                                }
                            )
                            mode_written = f"llm:{act.get('action')}"

                if mode_written:
                    self._write_status(gs, mode=mode_written)
                elif self._llm_future is not None and dec.reason in (
                    "moving_segment",
                    "planner_due",
                ):
                    self._write_status(gs, mode="policy_move+llm_pending")
                else:
                    self._write_status(gs, mode=dec.reason)

                elapsed = time.monotonic() - loop_t0
                sleep_s = max(0.3, self.settings.live_tick_s - elapsed)
                self._stop_event.wait(sleep_s)
        finally:
            self.shutdown()

    def _drone_mount_hold(self) -> bool:
        try:
            active = Path(DRONE_MOUNT_HOLD_FLAG).exists()
        except OSError:
            active = False
        prev = getattr(self, "_mount_hold_prev", False)
        self._mount_hold_prev = active
        if active and not prev:
            try:
                self.bridge.send("stop")
            except Exception:
                pass
        return active

    def _drone_planner_context(self, pos: tuple[float, float, float]) -> dict[str, Any]:
        raw = self.bridge.drone_state_snapshot()
        ids = raw.get("ids") or []
        if not ids:
            return {}
        count = min(len(ids), int(raw.get("count", len(ids))))
        pilot_names = raw.get("pilots") or []
        classes = raw.get("classes") or []
        modes = raw.get("modes") or []
        xs = raw.get("x") or []
        ys = raw.get("y") or []
        zs = raw.get("z") or []
        agls = raw.get("altAgl") or []
        bats = raw.get("battery") or []
        morts = raw.get("mortars") or []
        mmax = raw.get("mortarMax") or []
        cams = raw.get("camModes") or []
        results = raw.get("lastResult") or []

        def cell(arr: list[Any], i: int, default: Any) -> Any:
            return arr[i] if i < len(arr) else default

        parked: list[dict[str, Any]] = []
        mine: list[dict[str, Any]] = []
        for i in range(count):
            px = float(cell(xs, i, 0.0))
            pz = float(cell(zs, i, 0.0))
            dist = math.hypot(px - pos[0], pz - pos[2])
            owner = str(cell(pilot_names, i, ""))
            if not owner and dist < 120.0:
                parked.append(
                    {
                        "id": str(ids[i]),
                        "tier": str(cell(classes, i, "recon")),
                        "dist_m": round(dist, 1),
                        "pos": [round(px, 1), round(pz, 1)],
                    }
                )
            elif owner == self.bridge.drone_owner:
                mine.append(
                    {
                        "id": str(ids[i]),
                        "tier": str(cell(classes, i, "recon")),
                        "mode": str(cell(modes, i, "")),
                        "pos": [round(px, 1), round(float(cell(ys, i, 0.0)), 1), round(pz, 1)],
                        "agl": round(float(cell(agls, i, 0.0)), 1),
                        "mortars": f"{cell(morts, i, 0)}/{cell(mmax, i, 0)}",
                        "cam": str(cell(cams, i, "day")),
                        "batt": round(float(cell(bats, i, 0.0)), 1),
                        "result": str(cell(results, i, ""))[:110],
                    }
                )
        return {
            "owner_tag": self.bridge.drone_owner,
            "parked_nearby": parked[:4],
            "mine": mine[:3],
            "last_cmd_seq": int(raw.get("bridgeSeq", 0)),
            "last_bridge_result": str(raw.get("lastBridgeResult", ""))[:120],
        }

    def _last_mic_route_check(self, gs: Any) -> None:
        if not self.voice or not self.voice.ready.is_set() or self.voice.is_speaking.is_set():
            return
        if time.monotonic() - self._last_mic_route > 20.0:
            self._last_mic_route = time.monotonic()
            self.voice.route_dayz_mic()

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()

    def shutdown(self) -> None:
        self._running = False
        try:
            self.bridge.send("stop")
        except Exception:
            pass
        if self.admin is not None:
            self.admin.stop()
            self.admin = None
        if self.dialogue is not None:
            self.dialogue.stop()
        if self.voice is not None:
            self.voice.close()
        if self.input_dev is not None:
            self.input_dev.close()
        self._planner_exec.shutdown(wait=False, cancel_futures=True)
        self.bridge.close()
