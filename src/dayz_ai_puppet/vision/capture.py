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

    def _window_rect(self) -> dict[str, int] | None:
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
            ids = [s for s in search.stdout.split() if s.isdigit()]
            if not ids:
                return None
            geo = subprocess.run(
                [tool, "getwindowgeometry", "--shell", ids[-1]],
                capture_output=True, text=True, timeout=5, env=env,
            )
            return parse_xdotool_geometry(geo.stdout)
        except Exception as exc:
            log.debug("window rect lookup failed: %s", exc)
            return None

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
        region = self._window_rect()
        if region is not None:
            mon: dict[str, int] = region
        else:
            mon = {"top": 0, "left": 0, "width": 0, "height": 0}

        with mss.mss() as sct:
            if region is None:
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
