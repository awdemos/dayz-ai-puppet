"""Keyboard and mouse input via pydirectinput (Windows) or X11 XTEST (Linux/XWayland)."""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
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


class DayZInput:
    def __init__(
        self,
        backend: str = "auto",
        driver: Any | None = None,
        display: str = "",
        window_name: str = "DayZ",
    ) -> None:
        if backend == "auto":
            self._use_x11 = pydirectinput is None
        else:
            self._use_x11 = backend == "x11"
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
        key = KEY_MAP.get(direction)
        if key is None:
            log.warning("unknown move direction: %s", direction)
            return
        self._hold_key(key, duration)

    def move_axis(self, forward: float, right: float, duration: float = 1.0) -> None:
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
