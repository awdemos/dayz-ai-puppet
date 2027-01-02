"""Persistent uinput keyboard device and X11 window helpers (created once, kept open)."""

from __future__ import annotations

import fcntl
import os
import shutil
import struct
import subprocess
import time
from collections.abc import Iterable

EV_KEY = 0x01
EV_SYN = 0x00
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_DEV_SETUP = 0x405C5503
UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502


class UInputDevice:
    def __init__(self, keycodes: Iterable[int], display: str = ":1", warmup_s: float = 3.0) -> None:
        self.display = display
        self.codes = sorted(set(int(c) for c in keycodes))
        self.warmup_s = warmup_s
        self.fd: int | None = None
        self._held: set[int] = set()

    def open(self) -> None:
        if self.fd is not None:
            return
        fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(fd, UI_SET_EVBIT, EV_KEY)
            for code in self.codes:
                fcntl.ioctl(fd, UI_SET_KEYBIT, code)
            fcntl.ioctl(
                fd,
                UI_DEV_SETUP,
                struct.pack(
                    "<HHHH80sI", 3, 0x1D6B, 0x0201, 9, b"DayZAIPuppet Kbd".ljust(80, b"\0"), 0
                ),
            )
            fcntl.ioctl(fd, UI_DEV_CREATE)
        except Exception:
            os.close(fd)
            raise
        self.fd = fd
        time.sleep(self.warmup_s)

    def _emit(self, ev_type: int, code: int, value: int) -> None:
        if self.fd is None:
            raise RuntimeError("uinput device not open")
        os.write(self.fd, struct.pack("<qqHHi", 0, 0, ev_type, code, int(value)))
        os.write(self.fd, struct.pack("<qqHHi", 0, 0, EV_SYN, 0, 0))

    def key_down(self, code: int) -> None:
        self._emit(EV_KEY, code, 1)
        self._held.add(code)

    def key_up(self, code: int) -> None:
        self._emit(EV_KEY, code, 0)
        self._held.discard(code)

    def press(self, code: int) -> None:
        self.key_down(code)
        time.sleep(0.07)
        self.key_up(code)

    def close(self) -> None:
        if self.fd is None:
            return
        for code in list(self._held):
            try:
                self.key_up(code)
            except Exception:
                pass
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        except Exception:
            pass
        try:
            os.close(self.fd)
        except Exception:
            pass
        self.fd = None


class WindowManager:
    def __init__(self, display: str = ":1") -> None:
        self.display = display
        self._tool = (
            shutil.which("xdotool", path="/var/home/a/.linuxbrew/bin:/usr/bin:/bin") or "xdotool"
        )
        self._env = dict(os.environ, DISPLAY=display)
        self._env["PATH"] = "/var/home/a/.linuxbrew/bin:/usr/local/bin:/usr/bin:/bin"

    def _run(self, *args: str) -> str:
        r = subprocess.run(
            [self._tool, *args], capture_output=True, text=True, timeout=8, env=self._env
        )
        return r.stdout

    def find_named_window(self, exact_title: str) -> int | None:
        out = self._run("search", "--name", exact_title)
        for wid in out.split():
            name = self._run("getwindowname", wid).strip()
            if name == exact_title:
                return int(wid)
        return None

    def find_dayz_window(self) -> int | None:
        return self.find_named_window("DayZ")

    def find_launcher_window(self) -> int | None:
        return self.find_named_window("DayZ Launcher")

    def place_and_focus(self, x: int = 60, y: int = 30, w: int = 1600, h: int = 900) -> bool:
        wid = self.find_dayz_window()
        if wid is None:
            return False
        self._run("windowmove", str(wid), str(x), str(y))
        self._run("windowsize", str(wid), str(w), str(h))
        self._run("windowfocus", str(wid))
        self._run("windowraise", str(wid))
        return True

    def focus_window_id(self, wid: int) -> None:
        self._run("windowfocus", str(wid))
        self._run("windowraise", str(wid))

    def focus_dayz(self) -> bool:
        wid = self.find_dayz_window()
        if wid is None:
            return False
        self.focus_window_id(wid)
        return True

    def window_size(self, wid: int) -> tuple[int, int]:
        out = self._run("getwindowgeometry", "--shell", str(wid))
        vals = dict(x.split("=", 1) for x in out.splitlines() if "=" in x)
        return int(vals.get("WIDTH", 800)), int(vals.get("HEIGHT", 600))

    def key_down_key(self, key: str) -> None:
        self._run("keydown", key)

    def key_up_key(self, key: str) -> None:
        self._run("keyup", key)

    def press_key(self, key: str) -> None:
        self._run("key", key)

    def click_in_window(self, wid: int, rx: int, ry: int) -> None:
        subprocess.run(
            [
                self._tool,
                "mousemove",
                "--window",
                str(wid),
                str(int(rx)),
                str(int(ry)),
                "click",
                "1",
            ],
            capture_output=True,
            text=True,
            timeout=8,
            env=self._env,
        )

    def click_held_in_window(self, wid: int, rx: int, ry: int, hold_s: float = 0.15) -> None:
        self._run("mousemove", "--window", str(wid), str(int(rx)), str(int(ry)))
        time.sleep(0.08)
        self._run("mousedown", "1")
        time.sleep(hold_s)
        self._run("mouseup", "1")

    def press_key_held(self, key: str, hold_s: float = 0.15) -> None:
        self.key_down_key(key)
        time.sleep(hold_s)
        self.key_up_key(key)
