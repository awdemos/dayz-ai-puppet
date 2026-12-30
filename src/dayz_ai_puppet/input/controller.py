"""Keyboard and mouse input via pydirectinput (Windows), uinput, or X11 XTEST (Linux)."""

from __future__ import annotations

import ctypes
import fcntl
import logging
import os
import shutil
import struct
import subprocess
import time
from typing import Any

try:
    import pydirectinput
except (ImportError, AttributeError, OSError):
    pydirectinput = None

log = logging.getLogger(__name__)

KEY_MAP = {
    "forward": "w",
    "backward": "s",
    "left": "a",
    "right": "d",
}

MOUSE_BUTTONS = {"left": 1, "right": 3, "middle": 2}
X_KEYSYM_NAMES = {"shift": "Shift_L", "tab": "Tab", "space": "space", "esc": "Escape"}


def _find_xdotool() -> str | None:
    return shutil.which("xdotool")


class _X11Driver:
    """Lazy-loaded X11 XTEST driver for Linux and Proton/XWayland windows."""

    def __init__(self, display: str = "") -> None:
        self.display = display or os.environ.get("DISPLAY", ":1")
        self._x11: Any = None
        self._xtst: Any = None
        self._dpy: int | None = None

    def _ensure_libs(self) -> None:
        if self._x11 is not None and self._xtst is not None:
            return
        x11 = ctypes.cdll.LoadLibrary("libX11.so.6")
        xtst = ctypes.cdll.LoadLibrary("libXtst.so.6")
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XKeysymToKeycode.restype = ctypes.c_ubyte
        x11.XStringToKeysym.argtypes = [ctypes.c_char_p]
        x11.XStringToKeysym.restype = ctypes.c_ulong
        x11.XFlush.argtypes = [ctypes.c_void_p]
        xtst.XTestFakeKeyEvent.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong
        ]
        xtst.XTestFakeButtonEvent.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong
        ]
        xtst.XTestFakeRelativeMotionEvent.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_ulong
        ]
        self._x11 = x11
        self._xtst = xtst
        self._dpy = int(x11.XOpenDisplay(self.display.encode("utf-8")) or 0)
        if not self._dpy:
            raise RuntimeError(f"cannot open X11 display {self.display}")

    def _keycode(self, key: str) -> int:
        self._ensure_libs()
        assert self._x11 is not None and self._dpy is not None
        name = X_KEYSYM_NAMES.get(key.lower(), key)
        sym = self._x11.XStringToKeysym(name.encode("ascii"))
        return int(self._x11.XKeysymToKeycode(self._dpy, sym))

    def key_down(self, key: str) -> None:
        self._ensure_libs()
        assert self._xtst is not None and self._x11 is not None and self._dpy is not None
        self._xtst.XTestFakeKeyEvent(self._dpy, self._keycode(key), 1, 0)
        self._x11.XFlush(self._dpy)

    def key_up(self, key: str) -> None:
        self._ensure_libs()
        assert self._xtst is not None and self._x11 is not None and self._dpy is not None
        self._xtst.XTestFakeKeyEvent(self._dpy, self._keycode(key), 0, 0)
        self._x11.XFlush(self._dpy)

    def press(self, key: str) -> None:
        self.key_down(key)
        time.sleep(0.04)
        self.key_up(key)

    def mouse_down(self, button: str = "left") -> None:
        self._ensure_libs()
        assert self._xtst is not None and self._x11 is not None and self._dpy is not None
        b = MOUSE_BUTTONS.get(button, 1)
        self._xtst.XTestFakeButtonEvent(self._dpy, b, 1, 0)
        self._x11.XFlush(self._dpy)

    def mouse_up(self, button: str = "left") -> None:
        self._ensure_libs()
        assert self._xtst is not None and self._x11 is not None and self._dpy is not None
        b = MOUSE_BUTTONS.get(button, 1)
        self._xtst.XTestFakeButtonEvent(self._dpy, b, 0, 0)
        self._x11.XFlush(self._dpy)

    def relative_move(self, dx: int, dy: int) -> None:
        self._ensure_libs()
        assert self._xtst is not None and self._x11 is not None and self._dpy is not None
        self._xtst.XTestFakeRelativeMotionEvent(self._dpy, int(dx), int(dy), 0)
        self._x11.XFlush(self._dpy)

    def focus_window(self, title: str) -> bool:
        tool = _find_xdotool()
        if not tool:
            return False
        env = dict(os.environ, DISPLAY=self.display)
        try:
            res = subprocess.run(
                [tool, "search", "--onlyvisible", "--name", title],
                capture_output=True, text=True, timeout=5, env=env,
            )
            ids = [s for s in res.stdout.split() if s.isdigit()]
            if not ids:
                return False
            wid = ids[-1]
            for cid in ids:
                nm = subprocess.run(
                    [tool, "getwindowname", cid],
                    capture_output=True, text=True, timeout=5, env=env,
                ).stdout.strip()
                if nm == title or ("launcher" not in nm.lower() and title.lower() in nm.lower()):
                    wid = cid
                    break
            subprocess.run(
                [tool, "windowfocus", "--sync", wid],
                capture_output=True, timeout=5, env=env,
            )
            subprocess.run(
                [tool, "windowactivate", "--sync", wid],
                capture_output=True, timeout=5, env=env,
            )
            return True
        except Exception as exc:
            log.debug("focus_window failed: %s", exc)
            return False


EV_KEY = 1
EV_REL = 2
EV_SYN = 0
REL_X = 0
REL_Y = 1
UINPUT_BTN_LEFT = 0x110
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_SET_RELBIT = 0x40045566
UI_DEV_SETUP = 0x405C5503
UI_DEV_CREATE = 0x5501


def _build_uinput_keycodes() -> dict[str, int]:
    codes: dict[str, int] = {}
    for row in (
        "1234567890",
        "qwertyuiop",
        "asdfghjkl",
        "zxcvbnm",
    ):
        start = {"1234567890": 2, "qwertyuiop": 16, "asdfghjkl": 30, "zxcvbnm": 44}[row]
        for i, ch in enumerate(row):
            codes[ch] = start + i
    codes.update(
        {
            "esc": 1,
            "tab": 15,
            "shift": 42,
            "space": 57,
            "ctrl": 29,
        }
    )
    return codes


UINPUT_KEYCODES = _build_uinput_keycodes()
UINPUT_MOUSE_BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112}


def _uinput_available() -> bool:
    return os.path.exists("/dev/uinput") and os.access("/dev/uinput", os.W_OK)


class _UInputDriver:
    """Kernel-level virtual keyboard and mouse via /dev/uinput (separate kbd and mouse devices)."""

    def __init__(self, display: str = "") -> None:
        self.display = display or os.environ.get("DISPLAY", ":1")
        self._kfd: int | None = None
        self._mfd: int | None = None

    def _ensure_devices(self) -> None:
        if self._kfd is not None and self._mfd is not None:
            return
        kfd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(kfd, UI_SET_EVBIT, EV_KEY)
            for code in set(UINPUT_KEYCODES.values()):
                fcntl.ioctl(kfd, UI_SET_KEYBIT, code)
            setup_k = struct.pack(
                "<HHHH80sI",
                3, 0x1D6B, 0x0201, 1,
                b"DayZAIPuppet Kbd".ljust(80, b"\0"),
                0,
            )
            fcntl.ioctl(kfd, UI_DEV_SETUP, setup_k)
            fcntl.ioctl(kfd, UI_DEV_CREATE)
        except Exception:
            os.close(kfd)
            raise

        mfd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(mfd, UI_SET_EVBIT, EV_KEY)
            fcntl.ioctl(mfd, UI_SET_EVBIT, EV_REL)
            for btn in UINPUT_MOUSE_BUTTONS.values():
                fcntl.ioctl(mfd, UI_SET_KEYBIT, btn)
            fcntl.ioctl(mfd, UI_SET_RELBIT, REL_X)
            fcntl.ioctl(mfd, UI_SET_RELBIT, REL_Y)
            setup_m = struct.pack(
                "<HHHH80sI",
                3, 0x1D6B, 0x0202, 1,
                b"DayZAIPuppet Mouse".ljust(80, b"\0"),
                0,
            )
            fcntl.ioctl(mfd, UI_DEV_SETUP, setup_m)
            fcntl.ioctl(mfd, UI_DEV_CREATE)
        except Exception:
            os.close(mfd)
            self.close()
            raise

        self._kfd = kfd
        self._mfd = mfd
        time.sleep(2.0)

    def close(self) -> None:
        for attr in ("_kfd", "_mfd"):
            fd = getattr(self, attr)
            if fd is not None:
                try:
                    os.close(fd)
                finally:
                    setattr(self, attr, None)

    def _emit_kbd(self, ev_type: int, code: int, value: int) -> None:
        self._ensure_devices()
        assert self._kfd is not None
        os.write(self._kfd, struct.pack("<qqHHi", 0, 0, ev_type, code, int(value)))

    def _emit_mouse(self, ev_type: int, code: int, value: int) -> None:
        self._ensure_devices()
        assert self._mfd is not None
        os.write(self._mfd, struct.pack("<qqHHi", 0, 0, ev_type, code, int(value)))

    def _sync_kbd(self) -> None:
        self._emit_kbd(EV_SYN, 0, 0)

    def _sync_mouse(self) -> None:
        self._emit_mouse(EV_SYN, 0, 0)

    def _keycode(self, key: str) -> int:
        code = UINPUT_KEYCODES.get(key.lower())
        if code is None:
            raise ValueError(f"unsupported uinput key: {key}")
        return code

    def key_down(self, key: str) -> None:
        self._emit_kbd(EV_KEY, self._keycode(key), 1)
        self._sync_kbd()

    def key_up(self, key: str) -> None:
        self._emit_kbd(EV_KEY, self._keycode(key), 0)
        self._sync_kbd()

    def press(self, key: str) -> None:
        self.key_down(key)
        time.sleep(0.06)
        self.key_up(key)

    def mouse_down(self, button: str = "left") -> None:
        self._emit_mouse(EV_KEY, UINPUT_MOUSE_BUTTONS.get(button, 0x110), 1)
        self._sync_mouse()

    def mouse_up(self, button: str = "left") -> None:
        self._emit_mouse(EV_KEY, UINPUT_MOUSE_BUTTONS.get(button, 0x110), 0)
        self._sync_mouse()

    def relative_move(self, dx: int, dy: int) -> None:
        self._emit_mouse(EV_REL, REL_X, int(dx))
        self._emit_mouse(EV_REL, REL_Y, int(dy))
        self._sync_mouse()

    def _mouse_pos(self) -> tuple[int, int]:
        tool = _find_xdotool() or "xdotool"
        env = dict(os.environ, DISPLAY=self.display)
        out = subprocess.run(
            [tool, "getmouselocation"], capture_output=True, text=True, timeout=5, env=env
        ).stdout
        parts = dict(p.split(":") for p in out.split()[:2] if ":" in p)
        return int(parts["x"]), int(parts["y"])

    def focus_window(self, title: str) -> bool:
        tool = _find_xdotool()
        if not tool:
            return False
        env = dict(os.environ, DISPLAY=self.display)
        try:
            res = subprocess.run(
                [tool, "search", "--onlyvisible", "--name", title],
                capture_output=True, text=True, timeout=5, env=env,
            )
            ids = [s for s in res.stdout.split() if s.isdigit()]
            if not ids:
                return False
            wid = ids[-1]
            for cid in ids:
                nm = subprocess.run(
                    [tool, "getwindowname", cid],
                    capture_output=True, text=True, timeout=5, env=env,
                ).stdout.strip()
                if nm == title or ("launcher" not in nm.lower() and title.lower() in nm.lower()):
                    wid = cid
                    break
            geo = subprocess.run(
                [tool, "getwindowgeometry", "--shell", wid],
                capture_output=True, text=True, timeout=5, env=env,
            ).stdout
            vals = dict(line.split("=", 1) for line in geo.splitlines() if "=" in line)
            gx, gy = int(vals.get("X", 0)), int(vals.get("Y", 0))
            gw, gh = int(vals.get("WIDTH", 800)), int(vals.get("HEIGHT", 600))
            subprocess.run([tool, "windowfocus", wid], capture_output=True, timeout=5, env=env)
            self._ensure_devices()
            tx, ty = gx + min(gw - 40, 400), gy + min(gh - 20, 200)
            mx, my = self._mouse_pos()
            for _ in range(100):
                dx, dy = tx - mx, ty - my
                if abs(dx) <= 4 and abs(dy) <= 4:
                    break
                self.relative_move(max(-50, min(50, dx)), max(-50, min(50, dy)))
                time.sleep(0.03)
                mx, my = self._mouse_pos()
            self.mouse_down("left")
            time.sleep(0.08)
            self.mouse_up("left")
            return True
        except Exception as exc:
            log.debug("uinput focus_window failed: %s", exc)
            return False


class DayZInput:
    def __init__(
        self,
        backend: str = "auto",
        driver: Any | None = None,
        display: str = "",
        window_name: str = "DayZ",
    ) -> None:
        use_uinput = backend == "uinput" or (
            backend == "auto" and pydirectinput is None and _uinput_available()
        )
        if use_uinput:
            self._use_x11 = True
            self._driver = driver or _UInputDriver(display=display)
        else:
            self._use_x11 = pydirectinput is None if backend == "auto" else backend == "x11"
            self._driver = driver or (_X11Driver(display=display) if self._use_x11 else None)
        self.window_name = window_name
        self._active_keys: set[str] = set()

    def focus_puppet_window(self) -> bool:
        if self._use_x11 and self._driver is not None:
            return bool(self._driver.focus_window(self.window_name))
        return True

    def _require_pydirectinput(self) -> None:
        if self._use_x11:
            return
        if pydirectinput is None:
            raise RuntimeError(
                "pydirectinput is only available on Windows. "
                "On Linux select input_backend='x11' for X11 XTEST injection."
            )

    def move(self, direction: str, duration: float = 0.5) -> None:
        self._require_pydirectinput()
        key = KEY_MAP.get(direction)
        if key is None:
            log.warning("unknown move direction: %s", direction)
            return
        self._hold_key(key, duration)

    def move_axis(self, forward: float, right: float, duration: float = 1.0) -> None:
        self._require_pydirectinput()
        keys: list[str] = []
        if forward > 0:
            keys.append("w")
        elif forward < 0:
            keys.append("s")
        if right > 0:
            keys.append("d")
        elif right < 0:
            keys.append("a")

        if self._use_x11:
            assert self._driver is not None
            for k in keys:
                self._driver.key_down(k)
                self._active_keys.add(k)
            if duration > 0:
                time.sleep(duration)
            for k in keys:
                self._driver.key_up(k)
                self._active_keys.discard(k)
            return

        self._require_pydirectinput()
        for k in keys:
            pydirectinput.keyDown(k)
            self._active_keys.add(k)
        time.sleep(duration)
        for k in keys:
            pydirectinput.keyUp(k)
            self._active_keys.discard(k)
        log.debug("move_axis fwd=%.1f right=%.1f dur=%.1f keys=%s", forward, right, duration, keys)

    def look(self, delta_x: int, delta_y: int) -> None:
        if self._use_x11:
            assert self._driver is not None
            self._driver.relative_move(int(delta_x), int(delta_y))
            return
        self._require_pydirectinput()
        x, y = pydirectinput.position()
        pydirectinput.moveTo(x + delta_x, y + delta_y)
        log.debug("look dx=%d dy=%d", delta_x, delta_y)

    def interact(self) -> None:
        self._press_key("f")

    def toggle_inventory(self) -> None:
        self._press_key("tab")

    def shoot(self, duration: float = 0.1) -> None:
        if self._use_x11:
            assert self._driver is not None
            self._driver.mouse_down("left")
            if duration > 0:
                time.sleep(duration)
            self._driver.mouse_up("left")
            return
        self._require_pydirectinput()
        pydirectinput.mouseDown(button="left")
        time.sleep(duration)
        pydirectinput.mouseUp(button="left")
        log.debug("shoot dur=%.2f", duration)

    def crouch(self) -> None:
        self._press_key("c")

    def prone(self) -> None:
        self._press_key("z")

    def run_start(self) -> None:
        if self._use_x11:
            assert self._driver is not None
            self._driver.key_down("shift")
        else:
            self._require_pydirectinput()
            pydirectinput.keyDown("shift")
        self._active_keys.add("shift")

    def run_stop(self) -> None:
        if self._use_x11:
            assert self._driver is not None
            self._driver.key_up("shift")
        else:
            self._require_pydirectinput()
            pydirectinput.keyUp("shift")
        self._active_keys.discard("shift")

    def emergency_stop(self) -> None:
        if self._use_x11:
            assert self._driver is not None
            for key in list(self._active_keys):
                self._driver.key_up(key)
            self._active_keys.clear()
            try:
                self._driver.mouse_up("left")
                self._driver.mouse_up("right")
            except Exception:
                log.debug("mouse up failed during emergency stop", exc_info=True)
            return

        if pydirectinput is not None:
            for key in list(self._active_keys):
                pydirectinput.keyUp(key)
            self._active_keys.clear()
            try:
                pydirectinput.mouseUp(button="left")
                pydirectinput.mouseUp(button="right")
            except Exception:
                log.debug("mouseUp failed during emergency stop", exc_info=True)
        log.debug("emergency stop: all keys released")

    def _press_key(self, key: str) -> None:
        if self._use_x11:
            assert self._driver is not None
            self._driver.press(key)
            return
        self._require_pydirectinput()
        pydirectinput.press(key)

    def _hold_key(self, key: str, duration: float) -> None:
        if self._use_x11:
            assert self._driver is not None
            self._driver.key_down(key)
            self._active_keys.add(key)
            if duration > 0:
                time.sleep(duration)
            self._driver.key_up(key)
            self._active_keys.discard(key)
            return
        self._require_pydirectinput()
        pydirectinput.keyDown(key)
        self._active_keys.add(key)
        time.sleep(duration)
        pydirectinput.keyUp(key)
        self._active_keys.discard(key)
        log.debug("hold_key %s dur=%.2f", key, duration)
