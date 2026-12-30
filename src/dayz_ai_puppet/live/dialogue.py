"""Background dialogue thread: turns heard player speech into TTS voice replies."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from typing import Any


class DialogueManager:
    def __init__(
        self,
        planner: Any,
        voice: Any,
        gs_getter: Callable[[], Any],
        cooldown_s: float = 5.0,
    ) -> None:
        self.planner = planner
        self.voice = voice
        self.gs_getter = gs_getter
        self.cooldown_s = cooldown_s
        self._q: queue.Queue = queue.Queue(maxsize=4)
        self.stop_event = threading.Event()
        self._last_reply_ts = 0.0
        self._last_ambient_reply_ts = 0.0
        self.ambient_cooldown_s = 30.0
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

    def enqueue_heard(self, text: str, priority: bool = True) -> None:
        kind = "heard" if priority else "ambient"
        self._put((kind, text, time.monotonic()))

    def enqueue_greeting(self, note: str) -> None:
        self._put(("greet", note, time.monotonic()))

    def enqueue_say(self, text: str) -> None:
        self._put(("say", text, time.monotonic()))

    def _put(self, item: tuple) -> None:
        try:
            self._q.put_nowait(item)
        except queue.Full:
            try:
                self._q.get_nowait()
            except Exception:
                pass
            try:
                self._q.put_nowait(item)
            except Exception:
                pass

    def _run(self) -> None:
        while not self.stop_event.is_set():
            try:
                kind, text, ts = self._q.get(timeout=0.4)
            except queue.Empty:
                continue
            if time.monotonic() - ts > 90.0:
                continue
            if kind == "ambient":
                now_m = time.monotonic()
                if self.voice.is_speaking.is_set():
                    continue
                if now_m - self._last_ambient_reply_ts < self.ambient_cooldown_s:
                    continue
            elif kind == "heard":
                speak_wait = 0.0
                while self.voice.is_speaking.is_set() and speak_wait < 25.0:
                    time.sleep(0.5)
                    speak_wait += 0.5
                    if self.stop_event.is_set():
                        return
                if self.voice.is_speaking.is_set() or time.monotonic() - ts > 90.0:
                    continue
            elif self.voice.is_speaking.is_set():
                continue
            wait_cool = self.cooldown_s - (time.monotonic() - self._last_reply_ts)
            if wait_cool > 0:
                time.sleep(min(wait_cool, 4.0))
            try:
                gs = self.gs_getter()
                if kind == "say":
                    reply = text
                elif kind in ("heard", "ambient"):
                    reply = self.planner.reply_speech(text, gs)
                    if kind == "ambient":
                        self._last_ambient_reply_ts = time.monotonic()
                else:
                    reply = self.planner.reply_speech(None, gs, context_note=text)
                self._last_reply_ts = time.monotonic()
                self.voice.speak(reply)
            except Exception as exc:
                self.voice.error_log.append(f"dialogue error: {exc}")

    def stop(self) -> None:
        self.stop_event.set()
