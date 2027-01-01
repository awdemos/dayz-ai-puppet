"""DayZ window/screen capture using mss with base64 JPEG output."""

from __future__ import annotations

import base64
import io
import logging
import os
import subprocess
from typing import Any

import mss
import mss.tools
from PIL import Image

from dayz_ai_puppet.input.controller import _find_xdotool

log = logging.getLogger(__name__)


def parse_xdotool_geometry(text: str) -> dict[str, int] | None:
    values: dict[str, int] = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k in ("X", "Y", "WIDTH", "HEIGHT"):
            try:
                values[k] = int(v.strip())
            except ValueError:
                return None
    if not all(k in values for k in ("X", "Y", "WIDTH", "HEIGHT")):
        return None
    if values["WIDTH"] <= 0 or values["HEIGHT"] <= 0:
        return None
    return {
        "left": values["X"],
        "top": values["Y"],
        "width": values["WIDTH"],
        "height": values["HEIGHT"],
    }


_X11_STRUCTS: dict[str, Any] = {}


def _x11_libs() -> tuple[Any, Any]:
    import ctypes

    x11 = ctypes.cdll.LoadLibrary("libX11.so.6")

    class XImage(ctypes.Structure):
        _fields_ = [
            ("width", ctypes.c_int), ("height", ctypes.c_int),
            ("xoffset", ctypes.c_int), ("format", ctypes.c_int),
            ("data", ctypes.c_void_p), ("byte_order", ctypes.c_int),
            ("bitmap_unit", ctypes.c_int), ("bitmap_bit_order", ctypes.c_int),
            ("bitmap_pad", ctypes.c_int), ("depth", ctypes.c_int),
            ("bytes_per_line", ctypes.c_int), ("bits_per_pixel", ctypes.c_int),
            ("red_mask", ctypes.c_ulong), ("green_mask", ctypes.c_ulong),
            ("blue_mask", ctypes.c_ulong), ("obdata", ctypes.c_void_p),
        ]

    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XGetImage.restype = ctypes.POINTER(XImage)
    x11.XGetImage.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
        ctypes.c_uint, ctypes.c_uint, ctypes.c_ulong, ctypes.c_int,
    ]
    x11.XDestroyImage.argtypes = [ctypes.POINTER(XImage)]
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x11.XFree.argtypes = [ctypes.c_void_p]
    x11.XQueryTree.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_uint),
    ]
    x11.XGetGeometry.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
        ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
    ]
    return x11, XImage


class DayZVision:
    def __init__(
        self,
        width: int = 1280,
        height: int = 720,
        monitor: int = 1,
        quality: int = 85,
        display: str = "",
        window_name: str = "",
    ) -> None:
        self.width = width
        self.height = height
        self.monitor = monitor
        self.quality = quality
        self.display = display or os.environ.get("DISPLAY", ":1")
        self.window_name = window_name
        self.last_capture_blank = False
        self._cached_win_id: int | None = None

    def _window_id(self) -> int | None:
        if not self.window_name:
            return None
        tool = _find_xdotool()
        if not tool:
            return None
        env = dict(os.environ, DISPLAY=self.display)
        try:
            search = subprocess.run(
                [tool, "search", "--onlyvisible", "--name", self.window_name],
                capture_output=True, text=True, timeout=5, env=env,
            )
            ids = [int(s) for s in search.stdout.split() if s.isdigit()]
            if not ids:
                return None
            named: list[tuple[int, str]] = []
            for wid in ids:
                nm = subprocess.run(
                    [tool, "getwindowname", str(wid)],
                    capture_output=True, text=True, timeout=5, env=env,
                ).stdout.strip()
                named.append((wid, nm))
            # The launcher substring-matches "DayZ" and a lone launcher window
            # previously hijacked vision as if it were gameplay (F2); never
            # accept launcher-named windows, and never fall back to an
            # unverified window when the name check comes up empty.
            live = [(wid, nm) for wid, nm in named if "launcher" not in nm.lower()]
            if not live:
                return None
            exact = [wid for wid, nm in live if nm == self.window_name]
            if exact:
                return exact[-1]
            sub = [wid for wid, nm in live if self.window_name.lower() in nm.lower()]
            if sub:
                return sub[-1]
            return None
        except Exception as exc:
            log.debug("window id lookup failed: %s", exc)
            return None

    def _window_rect(self) -> dict[str, int] | None:
        wid = self._window_id()
        if wid is None:
            return None
        tool = _find_xdotool()
        assert tool is not None
        env = dict(os.environ, DISPLAY=self.display)
        try:
            geo = subprocess.run(
                [tool, "getwindowgeometry", "--shell", str(wid)],
                capture_output=True, text=True, timeout=5, env=env,
            )
            return parse_xdotool_geometry(geo.stdout)
        except Exception:
            return None

    def _child_window_ids(self, x11: Any, dpy: int, win_id: int) -> list[int]:
        import ctypes

        root_ret = ctypes.c_ulong()
        parent_ret = ctypes.c_ulong()
        children_ptr = ctypes.c_void_p()
        count = ctypes.c_uint()
        ok = x11.XQueryTree(
            ctypes.c_void_p(dpy), ctypes.c_ulong(win_id),
            ctypes.byref(root_ret), ctypes.byref(parent_ret),
            ctypes.byref(children_ptr), ctypes.byref(count),
        )
        if not ok or not children_ptr.value or count.value == 0:
            if children_ptr.value:
                x11.XFree(children_ptr)
            return []
        try:
            arr = ctypes.cast(children_ptr, ctypes.POINTER(ctypes.c_ulong))
            return [int(arr[i]) for i in range(count.value)]
        finally:
            x11.XFree(children_ptr)

    def _grab_xgetimage(self, win_id: int) -> Image.Image | None:
        import ctypes

        d = None
        try:
            x11, ximg_cls = _x11_libs()
            d = int(x11.XOpenDisplay(self.display.encode("utf-8")) or 0)
            if not d:
                return None

            def grab_one(target: int) -> Image.Image | None:
                root_r = ctypes.c_ulong()
                x = ctypes.c_int()
                y = ctypes.c_int()
                w = ctypes.c_uint()
                h = ctypes.c_uint()
                bw = ctypes.c_uint()
                dep = ctypes.c_uint()
                ok = x11.XGetGeometry(
                    ctypes.c_void_p(d), ctypes.c_ulong(target),
                    ctypes.byref(root_r), ctypes.byref(x), ctypes.byref(y),
                    ctypes.byref(w), ctypes.byref(h), ctypes.byref(bw), ctypes.byref(dep),
                )
                if not ok or w.value == 0 or h.value == 0:
                    return None
                img_ptr = x11.XGetImage(
                    ctypes.c_void_p(d), ctypes.c_ulong(target), 0, 0,
                    w.value, h.value, 0xFFFFFFFF, 2,
                )
                if not img_ptr:
                    return None
                try:
                    ptr = img_ptr.contents
                    raw = ctypes.string_at(ptr.data, ptr.bytes_per_line * ptr.height)
                    if ptr.bits_per_pixel == 32 and ptr.red_mask == 0xFF0000:
                        return Image.frombytes(
                            "RGBA", (ptr.width, ptr.height), raw,
                            "raw", "BGRA", ptr.bytes_per_line, 1,
                        ).convert("RGB")
                    return Image.frombytes(
                        "RGB", (ptr.width, ptr.height), raw,
                        "raw", "BGRX", ptr.bytes_per_line, 1,
                    )
                finally:
                    x11.XDestroyImage(img_ptr)

            candidates = list(reversed(self._child_window_ids(x11, d, win_id)))
            candidates.append(win_id)
            for target in candidates:
                im = grab_one(target)
                if im is not None and not self.image_is_black(im):
                    return im
            return None
        except Exception as exc:
            log.debug("XGetImage capture failed: %s", exc)
            return None
        finally:
            if d:
                try:
                    x11.XCloseDisplay(ctypes.c_void_p(d))
                except Exception:
                    pass

    @staticmethod
    def image_is_black(img: Any) -> bool:
        try:
            extrema = img.getextrema()
            highs = [hi for _lo, hi in extrema]
            return bool(highs) and all(
                isinstance(hi, (int, float)) and hi <= 2 for hi in highs
            )
        except Exception:
            return False

    def capture(self) -> Image.Image:
        wid = self._window_id()
        if wid is not None:
            ximg = self._grab_xgetimage(wid)
            if ximg is not None and not self.image_is_black(ximg):
                self.last_capture_blank = False
                if ximg.size != (self.width, self.height):
                    ximg = ximg.resize(
                        (self.width, self.height), Image.Resampling.LANCZOS
                    )
                return ximg

        self._cached_win_id = None
        with mss.mss() as sct:
            mon = sct.monitors[self.monitor]
            shot = sct.grab(mon)
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        self.last_capture_blank = self.image_is_black(img)
        if img.size != (self.width, self.height):
            img = img.resize((self.width, self.height), Image.Resampling.LANCZOS)
        return img

    def capture_base64(self) -> str:
        img = self.capture()
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=self.quality)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"
