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
X_KEYSYM_NAMES = {
    "shift": "Shift_L",
    "tab": "Tab",
    "space": "space",
    "esc": "Escape",
    "escape": "Escape",
    "enter": "Return",
    "return": "Return",
    "backspace": "BackSpace",
    "delete": "Delete",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "Page_Up",
    "pagedown": "Page_Down",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "alt": "Alt_L",
    "meta": "Super_L",
    "win": "Super_L",
    "capslock": "Caps_Lock",
    "kp_enter": "KP_Enter",
}


def _find_xdotool() -> str | None:
    return shutil.which("xdotool")


class _X11Driver:
    """Lazy-loaded X11 XTEST driver for Linux and Proton/XWayland windows.

    XTEST is the only input path that reaches a window on Xvfb: the Xvfb
    server never reads /dev/input, so uinput mouse/keyboard events are
    invisible to Proton games running under it. XTEST events are injected
    into the X server itself and respect pointer grabs, which is what a
    captured (in-world) game window needs for relative mouse look.
    """

    # ButtonPressMask | ButtonReleaseMask | PointerMotionMask
    GRAB_EVENT_MASK = 4 | 8 | 64

    def __init__(self, display: str = "") -> None:
        self.display = display or os.environ.get("DISPLAY", ":1")
        self._x11: Any = None
        self._xtst: Any = None
        self._dpy: int | None = None
        self._pointer_grabbed = False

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
        x11.XDefaultScreen.argtypes = [ctypes.c_void_p]
        x11.XDefaultScreen.restype = ctypes.c_int
        x11.XGrabPointer.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_uint,
            ctypes.c_int, ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.c_ulong,
        ]
        x11.XGrabPointer.restype = ctypes.c_int
        x11.XUngrabPointer.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XUngrabPointer.restype = ctypes.c_int
        xtst.XTestFakeKeyEvent.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong
        ]
        xtst.XTestFakeButtonEvent.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong
        ]
        xtst.XTestFakeRelativeMotionEvent.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_ulong
        ]
        xtst.XTestFakeMotionEvent.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong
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

    def relative_move(self, dx: int, dy: int, step: int = 96, delay: float = 0.012) -> None:
        """Relative pointer motion, split into small chunks.

        A single huge relative event can be clamped or dropped by the game's
        input pipeline; several small events per frame are consumed reliably.
        The chunk deltas always sum exactly to (dx, dy).
        """
        self._ensure_libs()
        assert self._xtst is not None and self._x11 is not None and self._dpy is not None
        dx, dy = int(dx), int(dy)
        n = max(1, -(-max(abs(dx), abs(dy)) // max(1, step)))
        if n == 1:
            self._xtst.XTestFakeRelativeMotionEvent(self._dpy, dx, dy, 0)
            self._x11.XFlush(self._dpy)
            return
        xs = _split_delta(dx, n)
        ys = _split_delta(dy, n)
        for i in range(n):
            self._xtst.XTestFakeRelativeMotionEvent(self._dpy, xs[i], ys[i], 0)
            time.sleep(delay)
        self._x11.XFlush(self._dpy)

    def absolute_move(self, x: int, y: int) -> None:
        self._ensure_libs()
        assert self._xtst is not None and self._x11 is not None and self._dpy is not None
        screen = int(self._x11.XDefaultScreen(self._dpy))
        self._xtst.XTestFakeMotionEvent(self._dpy, screen, int(x), int(y), 0)
        self._x11.XFlush(self._dpy)

    def grab_pointer(self, window_id: int) -> int:
        """XGrabPointer confined to window_id. Returns the raw X status.

        0 = GrabSuccess (we hold it); 13 = AlreadyGrabbed (the game/Wine
        already holds the grab, which is also fine: XTEST events route to
        the grab window either way).
        """
        self._ensure_libs()
        assert self._x11 is not None and self._dpy is not None
        return int(
            self._x11.XGrabPointer(
                self._dpy, int(window_id), 0, self.GRAB_EVENT_MASK, 0, 0,
                int(window_id), 0, 0,
            )
        )

    def ungrab_pointer(self) -> None:
        self._ensure_libs()
        assert self._x11 is not None and self._dpy is not None
        self._x11.XUngrabPointer(self._dpy, 0)
        self._x11.XFlush(self._dpy)

    def ensure_pointer_capture(self, title: str) -> bool:
        """Best-effort pointer capture so relative motion reaches the game.

        In-world DayZ (via Wine) holds its own pointer grab; when it does not
        (menus, death screen, lost focus) we grab it ourselves, confined to
        the window, so XTEST relative motion is routed to the game window.
        """
        wid = self.window_id(title)
        if wid is None:
            return False
        rc = self.grab_pointer(wid)
        self._pointer_grabbed = rc == 0
        log.debug("pointer capture title=%s wid=%s status=%s", title, wid, rc)
        return True

    def release_pointer_capture(self) -> None:
        if getattr(self, "_pointer_grabbed", False):
            try:
                self.ungrab_pointer()
            finally:
                self._pointer_grabbed = False

    def window_id(self, title: str) -> int | None:
        tool = _find_xdotool()
        if not tool:
            return None
        env = dict(os.environ, DISPLAY=self.display)
        try:
            res = subprocess.run(
                [tool, "search", "--onlyvisible", "--name", title],
                capture_output=True, text=True, timeout=5, env=env,
            )
            ids = [s for s in res.stdout.split() if s.isdigit()]
            if not ids:
                return None
            wid = ids[-1]
            for cid in ids:
                nm = subprocess.run(
                    [tool, "getwindowname", cid],
                    capture_output=True, text=True, timeout=5, env=env,
                ).stdout.strip()
                if nm == title or ("launcher" not in nm.lower() and title.lower() in nm.lower()):
                    wid = cid
                    break
            return int(wid)
        except Exception as exc:
            log.debug("window_id failed: %s", exc)
            return None

    def window_geometry(self, title: str) -> tuple[int, int, int, int] | None:
        """(x, y, width, height) in root coordinates, or None."""
        wid = self.window_id(title)
        tool = _find_xdotool()
        if wid is None or not tool:
            return None
        env = dict(os.environ, DISPLAY=self.display)
        try:
            geo = subprocess.run(
                [tool, "getwindowgeometry", "--shell", str(wid)],
                capture_output=True, text=True, timeout=5, env=env,
            ).stdout
            vals = dict(line.split("=", 1) for line in geo.splitlines() if "=" in line)
            return (
                int(vals.get("X", 0)),
                int(vals.get("Y", 0)),
                int(vals.get("WIDTH", 800)),
                int(vals.get("HEIGHT", 600)),
            )
        except Exception as exc:
            log.debug("window_geometry failed: %s", exc)
            return None

    def focus_window(self, title: str) -> bool:
        wid = self.window_id(title)
        if wid is None:
            return False
        tool = _find_xdotool()
        assert tool is not None
        env = dict(os.environ, DISPLAY=self.display)
        try:
            subprocess.run(
                [tool, "windowfocus", "--sync", str(wid)],
                capture_output=True, timeout=5, env=env,
            )
            subprocess.run(
                [tool, "windowactivate", "--sync", str(wid)],
                capture_output=True, timeout=5, env=env,
            )
            return True
        except Exception as exc:
            log.debug("focus_window failed: %s", exc)
            return False


def _split_delta(total: int, n: int) -> list[int]:
    """Split total into n integer chunks that sum exactly to total."""
    base, rem = divmod(total, n)
    return [base + (1 if i < rem else 0) for i in range(n)]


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
            "escape": 1,
            "tab": 15,
            "backspace": 14,
            "enter": 28,
            "return": 28,
            "ctrl": 29,
            "control": 29,
            "shift": 42,
            "alt": 56,
            "space": 57,
            "capslock": 58,
            "f11": 87,
            "f12": 88,
            "kp_enter": 96,
            "home": 102,
            "up": 103,
            "left": 105,
            "right": 106,
            "end": 107,
            "down": 108,
            "insert": 110,
            "delete": 111,
            "meta": 125,
            "win": 125,
            "super": 125,
        }
    )
    for i in range(1, 11):
        codes[f"f{i}"] = 58 + i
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
            # Pointer positioning and the capture click must go through XTEST:
            # uinput mouse events never reach a window on Xvfb (the X server
            # does not read /dev/input), so the old relative-move loop was a
            # no-op and the click landed wherever the X pointer already was.
            xdrv = _X11Driver(display=self.display)
            tx, ty = gx + min(gw - 40, 400), gy + min(gh - 20, 200)
            xdrv.absolute_move(tx, ty)
            time.sleep(0.05)
            xdrv.mouse_down("left")
            time.sleep(0.08)
            xdrv.mouse_up("left")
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
        self._xmouse: _X11Driver | None = None
        self._xkey: _X11Driver | None = None

    def _mouse_driver(self) -> Any:
        """Driver used for mouse look/clicks.

        On Xvfb (this stack's game display) uinput mouse events are invisible
        to the X server, so even with the uinput keyboard backend the mouse
        must be injected through XTEST. Note _use_x11 is True for BOTH the
        x11 and uinput keyboard backends, so route on the driver type, not
        the flag.
        """
        drv = self._driver
        if drv is not None and hasattr(drv, "relative_move") and hasattr(drv, "mouse_down"):
            return drv
        if self._xmouse is None:
            display = getattr(self._driver, "display", "") or ""
            self._xmouse = _X11Driver(display=display)
        return self._xmouse

    def _xkey_driver(self) -> _X11Driver:
        if self._xkey is None:
            display = getattr(self._driver, "display", "") or ""
            self._xkey = _X11Driver(display=display)
        return self._xkey

    def ensure_mouse_capture(self) -> bool:
        """Grab the pointer for the game window so relative look routes to it."""
        cap = getattr(self._mouse_driver(), "ensure_pointer_capture", None)
        if not callable(cap):
            return False
        try:
            return bool(cap(self.window_name))
        except Exception as exc:
            log.debug("ensure_mouse_capture failed: %s", exc)
            return False

    def click(
        self,
        button: str = "left",
        window_x: int | None = None,
        window_y: int | None = None,
        hold_s: float = 0.06,
    ) -> bool:
        """Click at root coords, or at window-relative coords of the game window."""
        md = self._mouse_driver()
        if not hasattr(md, "absolute_move"):
            return False
        if window_x is not None and window_y is not None:
            geo_fn = getattr(md, "window_geometry", None)
            geo = geo_fn(self.window_name) if callable(geo_fn) else None
            if geo is None:
                log.warning("click: cannot resolve geometry for %r", self.window_name)
                return False
            gx, gy, _, _ = geo
            md.absolute_move(gx + int(window_x), gy + int(window_y))
            time.sleep(0.04)
        md.mouse_down(button)
        time.sleep(hold_s)
        md.mouse_up(button)
        log.debug("click button=%s win=(%s,%s)", button, window_x, window_y)
        return True

    def focus_puppet_window(self) -> bool:
        if self._use_x11 and self._driver is not None:
            return bool(self._driver.focus_window(self.window_name))
        if self._driver is not None:
            focus = getattr(self._driver, "focus_window", None)
            if callable(focus):
                return bool(focus(self.window_name))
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
        if self._use_x11 or pydirectinput is None:
            md = self._mouse_driver()
            if hasattr(md, "relative_move"):
                self.ensure_mouse_capture()
                md.relative_move(int(delta_x), int(delta_y))
                log.debug("look dx=%d dy=%d", delta_x, delta_y)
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
        for driver in (self._driver, self._xmouse):
            release = getattr(driver, "release_pointer_capture", None)
            if callable(release):
                try:
                    release()
                except Exception:
                    log.debug("pointer ungrab failed during emergency stop", exc_info=True)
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
        if self._driver is not None:
            try:
                self._driver.press(key)
                return
            except ValueError:
                log.debug("uinput key %r unsupported; using XTEST fallback", key)
                self._xkey_driver().press(key)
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

        if self._driver is not None and key in UINPUT_KEYCODES:
            self._driver.key_down(key)
            self._active_keys.add(key)
            if duration > 0:
                time.sleep(duration)
            self._driver.key_up(key)
            self._active_keys.discard(key)
            return
        if self._driver is None:
            # No uinput driver at all (e.g. Windows/pydirectinput backend)
            self._require_pydirectinput()
            pydirectinput.keyDown(key)
            self._active_keys.add(key)
            if duration > 0:
                time.sleep(duration)
            pydirectinput.keyUp(key)
            self._active_keys.discard(key)
            return
        # uinput keycode map lacks this key: XTEST fallback
        xk = self._xkey_driver()
        xk.key_down(key)
        self._active_keys.add(key)
        time.sleep(duration)
        xk.key_up(key)
        self._active_keys.discard(key)
        log.debug("hold_key %s dur=%.2f (xtest fallback)", key, duration)
