"""In-game voice loop: virtual mic, PTT Piper TTS output, and VOIP Whisper STT input."""

from __future__ import annotations

import json
import math
import queue
import re
import subprocess
import tempfile
import threading
import time
import uuid
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

from dayz_ai_puppet.live.ptt import UInputDevice, WindowManager


def _poll_env() -> dict[str, str]:
    import os

    env = dict(os.environ)
    env["PATH"] = "/usr/local/bin:/usr/bin:/bin"
    return env


POLL_ENV = _poll_env()


def _pactl(*args: str) -> str:
    r = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=10, env=POLL_ENV)
    return r.stdout


def parse_short_id_name(text: str) -> dict[int, str]:
    out: dict[int, str] = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) < 2 and len(line.split()) >= 2:
            parts = line.split(None, 2)
        try:
            out[int(parts[0])] = parts[1]
        except (ValueError, IndexError):
            continue
    return out


def parse_short_so_to_source(text: str) -> dict[int, int]:
    out: dict[int, int] = {}
    for line in text.splitlines():
        nums = line.split()
        if len(nums) >= 2 and nums[0].isdigit() and nums[1].isdigit():
            out[int(nums[0])] = int(nums[1])
    return out


def parse_block_indices(text: str, header: str, needle: str) -> list[int]:
    indices: list[int] = []
    for block in text.split(header)[1:]:
        head = block.splitlines()[0].strip()
        body = block[:4000]
        if needle in body and head.split()[0].isdigit():
            indices.append(int(head.split()[0]))
    return indices


def clean_speech_text(text: str) -> str:
    import zlib

    t = " ".join(str(text or "").split()).strip(" '\"")
    low = t.lower().strip(" .,!")
    boilerplate = (
        "thanks for watching",
        "thank you for watching",
        "subtitles by",
        "amara.org",
        "please subscribe",
        "thank you for listening",
        "come unto me",
        "heavy laden",
        "in the lord",
    )
    if any(b in low for b in boilerplate):
        return ""
    if low in {"you", "yeah", "bye", "okay", "ok", "mm", "hmm", "uh", "um"}:
        return ""
    letters = sum(1 for c in low if c.isalpha())
    if letters < 3:
        return ""
    if re.search(r"\b(\w+)\b(?:\s+\1\b){2,}", low):
        return ""
    if re.search(r"\b(\w+(?:\s+\w+){1,3})\b(?:[,.!?]+\s*|\s+)\1\b", low):
        return ""
    if len(t) > 24:
        comp_ratio = len(t.encode("utf-8")) / max(1, len(zlib.compress(t.encode("utf-8"))))
        if comp_ratio > 2.5:
            return ""
    return t


class WorkerClient:
    """Persistent subprocess with file-based JSON response handshake (no pipe read hangs)."""

    def __init__(self, cmd: list[str], work_dir: Path, ready_timeout_s: float = 120.0) -> None:
        self.cmd = list(cmd)
        self.work_dir = Path(work_dir)
        self.ready_timeout_s = ready_timeout_s
        self.proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._err_fh = None

    def start(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            return
        self.work_dir.mkdir(parents=True, exist_ok=True)
        ready = self.work_dir / f"ready-{uuid.uuid4().hex}"
        err_path = self.work_dir / f"stderr-{uuid.uuid4().hex[:8]}.log"
        self._err_fh = open(err_path, "ab")
        self.proc = subprocess.Popen(
            [*self.cmd, "--ready-file", str(ready)],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=self._err_fh,
            text=True,
            bufsize=1,
            start_new_session=True,
        )
        deadline = time.time() + self.ready_timeout_s
        while time.time() < deadline:
            if ready.exists():
                return
            if self.proc.poll() is not None:
                raise RuntimeError(f"worker exited early rc={self.proc.returncode}, see {err_path}")
            time.sleep(0.2)
        raise RuntimeError(f"worker not ready within {self.ready_timeout_s}s")

    def request(self, payload: dict[str, Any], timeout_s: float = 60.0) -> dict[str, Any]:
        with self._lock:
            self.start()
            assert self.proc is not None and self.proc.stdin is not None
            resp = self.work_dir / f"resp-{uuid.uuid4().hex}.json"
            req = dict(payload, resp_path=str(resp))
            try:
                self.proc.stdin.write(json.dumps(req) + "\n")
                self.proc.stdin.flush()
            except Exception as e:
                self.stop()
                raise RuntimeError(f"worker stdin write failed: {e}") from e
            deadline = time.time() + timeout_s
            while time.time() < deadline:
                if resp.exists():
                    try:
                        data = json.loads(resp.read_text(encoding="utf-8"))
                    finally:
                        resp.unlink(missing_ok=True)
                    return data
                if self.proc.poll() is not None:
                    self.stop()
                    raise RuntimeError(f"worker died during request rc={self.proc.returncode}")
                time.sleep(0.1)
            raise TimeoutError(f"worker request timed out after {timeout_s}s")

    def stop(self) -> None:
        p = self.proc
        self.proc = None
        if p is not None:
            try:
                if p.stdin:
                    p.stdin.close()
            except Exception:
                pass
            try:
                import os
                import signal

                os.killpg(p.pid, signal.SIGTERM)
            except Exception:
                pass
            try:
                p.wait(timeout=4)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        if self._err_fh is not None:
            try:
                self._err_fh.close()
            except Exception:
                pass
            self._err_fh = None


class VoiceSystem:
    def __init__(
        self,
        settings: Any,
        on_speech: Callable[..., None] | None = None,
        on_speech_start: Callable[[], None] | None = None,
        status_file: str = "",
    ) -> None:
        self.settings = settings
        self.on_speech = on_speech
        self.on_speech_start = on_speech_start
        import os

        self.wm = WindowManager(os.environ.get("DISPLAY", ":1"))
        self.is_speaking = threading.Event()
        self.stop_event = threading.Event()
        self.ready = threading.Event()
        self.stt_ready = False
        self.mic_routed = False
        self.module_ids: list[str] = []
        self.original_source_name = ""
        self.ptt: UInputDevice | None = None
        self.tts: WorkerClient | None = None
        self.stt: WorkerClient | None = None
        self.parec_proc: subprocess.Popen | None = None
        self._threads: list[threading.Thread] = []
        self._speak_lock = threading.Lock()
        self._utt_q: queue.Queue = queue.Queue(maxsize=1)
        self.work_dir = Path(tempfile.mkdtemp(prefix="dayz-voice-"))
        self.history_file = self.work_dir / "voice_history.jsonl"
        self.last_spoken = ""
        self.last_heard = ""
        self.speak_count = 0
        self.stt_count = 0
        self.error_log: list[str] = []

    def _record(self, kind: str, text: str, extra: dict[str, Any] | None = None) -> None:
        rec = {"ts": round(time.time(), 3), "kind": kind, "text": text, **(extra or {})}
        with self.history_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def setup_audio_nodes(self) -> None:
        sink_name = self.settings.voice_sink_name
        src_name = self.settings.voice_source_name
        existing_sinks = parse_short_id_name(_pactl("list", "short", "sinks"))
        if not any(n == sink_name for n in existing_sinks.values()):
            out = _pactl(
                "load-module",
                "module-null-sink",
                f"sink_name={sink_name}",
                "sink_properties=device.description=DayZAIPuppetVoice",
            ).strip()
            for tok in out.split():
                if tok.isdigit():
                    self.module_ids.append(tok)
                    break
        existing_sources = parse_short_id_name(_pactl("list", "short", "sources"))
        if not any(n == src_name for n in existing_sources.values()):
            out = _pactl(
                "load-module",
                "module-remap-source",
                f"source_name={src_name}",
                f"master={sink_name}.monitor",
            ).strip()
            for tok in out.split():
                if tok.isdigit():
                    self.module_ids.append(tok)
                    break
        _pactl("set-source-volume", src_name, "100%")
        sinks_after = parse_short_id_name(_pactl("list", "short", "sinks"))
        sources_after = parse_short_id_name(_pactl("list", "short", "sources"))
        if not any(n == sink_name for n in sinks_after.values()):
            raise RuntimeError("virtual voice sink missing after load-module")
        if not any(n == src_name for n in sources_after.values()):
            raise RuntimeError("virtual voice source missing after remap load-module")

    def route_dayz_mic(self) -> bool:
        try:
            return self._route_dayz_mic_inner()
        except Exception as e:
            self.error_log.append(f"route_dayz_mic error: {e}")
            self.mic_routed = False
            return False

    def _route_dayz_mic_inner(self) -> bool:
        blocks = _pactl("list", "source-outputs")
        so_indices = parse_block_indices(blocks, "Source Output #", 'application.name = "DayZ"')
        if not so_indices:
            # Fallback: 16000Hz mono capture stream
            for line in _pactl("list", "short", "source-outputs").splitlines():
                if "16000Hz" in line and "1ch" in line and line.split()[0].isdigit():
                    so_indices.append(int(line.split()[0]))
        if not so_indices:
            self.mic_routed = False
            return False
        sources = parse_short_id_name(_pactl("list", "short", "sources"))
        so_map = parse_short_so_to_source(_pactl("list", "short", "source-outputs"))
        target_src_idx = next(
            (i for i, n in sources.items() if n == self.settings.voice_source_name), None
        )
        if target_src_idx is None:
            self.mic_routed = False
            return False

        first_id = so_indices[0]
        if not self.original_source_name and first_id in so_map:
            self.original_source_name = sources.get(so_map[first_id], "")

        for idx in so_indices:
            _pactl("move-source-output", str(idx), self.settings.voice_source_name)
            _pactl("set-source-output-volume", str(idx), "100%")

        so_after = parse_short_so_to_source(_pactl("list", "short", "source-outputs"))
        self.mic_routed = all(so_after.get(i) == target_src_idx for i in so_indices)
        return self.mic_routed

    def dayz_monitor_source(self) -> str:
        sinks = parse_short_id_name(_pactl("list", "short", "sinks"))
        inputs_txt = _pactl("list", "short", "sink-inputs")
        si_to_sink: dict[int, int] = {}
        for line in inputs_txt.splitlines():
            nums = line.split()
            if len(nums) >= 2 and nums[0].isdigit() and nums[1].isdigit():
                si_to_sink[int(nums[0])] = int(nums[1])
        full_inputs = _pactl("list", "sink-inputs")
        dayz_sis = parse_block_indices(full_inputs, "Sink Input #", 'application.name = "DayZ"')
        if dayz_sis and dayz_sis[0] in si_to_sink:
            sname = sinks.get(si_to_sink[dayz_sis[0]])
            if sname:
                return sname + ".monitor"
        for line in _pactl("info").splitlines():
            if line.startswith("Default Sink:"):
                return line.split(":", 1)[1].strip() + ".monitor"
        return ""

    def start_workers(self, listen: bool = True) -> None:
        self.setup_audio_nodes()
        tts_script = str(Path(__file__).with_name("tts_worker.py"))
        self.tts = WorkerClient(
            [self.settings.voice_tts_python, tts_script, "--model", self.settings.voice_tts_model],
            self.work_dir,
            ready_timeout_s=120.0,
        )
        self.tts.start()

        if self.settings.voice_input_mode != "xtest" and self.ptt is None:
            self.ptt = UInputDevice(
                [self.settings.voice_ptt_code, 15, 28, 57], display=":1", warmup_s=3.5
            )
            self.ptt.open()

        if listen:
            stt_script = str(Path(__file__).with_name("stt_worker.py"))
            self.stt = WorkerClient(
                [
                    self.settings.voice_stt_python,
                    stt_script,
                    "--model",
                    self.settings.voice_whisper_model,
                ],
                self.work_dir,
                ready_timeout_s=120.0,
            )
            self.stt.start()
            self.stt_ready = True
            t_cap = threading.Thread(target=self._capture_loop, daemon=True)
            t_stt = threading.Thread(target=self._stt_loop, daemon=True)
            t_cap.start()
            t_stt.start()
            self._threads.append(t_cap)
            self._threads.append(t_stt)
        try:
            self.route_dayz_mic()
        except Exception as e:
            self.error_log.append(f"initial route_dayz_mic failed: {e}")
        self.ready.set()

    def start_background(self, listen: bool = True) -> None:
        t = threading.Thread(target=self._bg_start_safe, args=(listen,), daemon=True)
        self._threads.append(t)
        t.start()

    def _bg_start_safe(self, listen: bool) -> None:
        try:
            self.start_workers(listen=listen)
        except BaseException as e:
            self.error_log.append(f"voice startup failed: {type(e).__name__}: {e}")
        finally:
            self.ready.set()

    def speak(self, text: str) -> dict[str, Any]:
        with self._speak_lock:
            return self._speak_inner(text)

    def _speak_inner(self, text: str) -> dict[str, Any]:
        text = " ".join(str(text or "").split()).strip()
        if not text:
            return {"ok": False, "error": "empty text"}
        use_uinput = getattr(self.settings, "voice_input_mode", "xtest") != "xtest"
        if self.tts is None or (use_uinput and self.ptt is None):
            self.tts_init_inline()

        self.is_speaking.set()
        while True:
            try:
                self._utt_q.get_nowait()
            except queue.Empty:
                break
        try:
            if self.on_speech_start is not None:
                try:
                    self.on_speech_start()
                except Exception:
                    pass

            wav_path = self.work_dir / f"tts-{uuid.uuid4().hex[:10]}.wav"
            res = self.tts.request({"text": text[:230], "wav_path": str(wav_path)}, timeout_s=60.0)
            if not res.get("ok") or not wav_path.exists():
                return {"ok": False, "error": str(res.get("error", "tts failed"))}

            dur = 3.0
            try:
                with wave.open(str(wav_path), "rb") as wf:
                    dur = max(0.5, wf.getnframes() / float(wf.getframerate()))
            except Exception:
                pass

            self.route_dayz_mic()
            wid = self.wm.find_dayz_window()
            if wid is not None:
                self.wm.focus_window_id(wid)
            time.sleep(0.2)

            paplay_rc = -1
            self._ptt_down(use_uinput)
            try:
                time.sleep(0.3)
                r = subprocess.run(
                    ["paplay", f"--device={self.settings.voice_sink_name}", str(wav_path)],
                    capture_output=True,
                    text=True,
                    timeout=max(20.0, dur * 2.0 + 15.0),
                    env=POLL_ENV,
                )
                paplay_rc = r.returncode
            except Exception as e:
                self.error_log.append(f"paplay error: {e}")
            finally:
                time.sleep(0.4)
                self._ptt_up(use_uinput)

            wav_path.unlink(missing_ok=True)
            self.last_spoken = text
            self.speak_count += 1
            self._record(
                "spoken",
                text,
                {"duration_s": round(dur, 2), "paplay_rc": paplay_rc, "routed": self.mic_routed},
            )
            return {"ok": True, "duration_s": dur, "paplay_rc": paplay_rc, "text": text}
        finally:
            self._ptt_up(use_uinput)
            time.sleep(1.0)
            self.is_speaking.clear()

    def _ptt_down(self, use_uinput: bool) -> None:
        if use_uinput and self.ptt is not None:
            self.ptt.key_down(self.settings.voice_ptt_code)
        else:
            self.wm.key_down_key(self.settings.voice_ptt_key)

    def _ptt_up(self, use_uinput: bool) -> None:
        try:
            if use_uinput and self.ptt is not None:
                self.ptt.key_up(self.settings.voice_ptt_code)
            elif not use_uinput:
                self.wm.key_up_key(self.settings.voice_ptt_key)
        except Exception:
            pass

    def tts_init_inline(self) -> None:
        if self.tts is None:
            self.setup_audio_nodes()
            tts_script = str(Path(__file__).with_name("tts_worker.py"))
            self.tts = WorkerClient(
                [
                    self.settings.voice_tts_python,
                    tts_script,
                    "--model",
                    self.settings.voice_tts_model,
                ],
                self.work_dir,
            )
            self.tts.start()
        if self.ptt is None and getattr(self.settings, "voice_input_mode", "xtest") != "xtest":
            self.ptt = UInputDevice([self.settings.voice_ptt_code], display=":1", warmup_s=3.5)
            self.ptt.open()

    def _read_exact(self, pipe: Any, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = pipe.read(n - len(buf))
            if not chunk:
                return b""
            buf.extend(chunk)
        return bytes(buf)

    def _capture_loop(self) -> None:
        while not self.stop_event.is_set():
            mon = self.dayz_monitor_source()
            cmd = [
                "parec",
                f"--device={mon}",
                "--format=s16le",
                "--rate=16000",
                "--channels=1",
                "--latency-msec=120",
            ]
            try:
                proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=POLL_ENV
                )
                self.parec_proc = proc
                assert proc.stdout is not None
                noise_floor = 250.0
                in_speech = False
                buf: list[bytes] = []
                speech_chunks = 0
                silence_chunks = 0
                import collections

                preroll_dq: collections.deque = collections.deque(maxlen=3)

                while not self.stop_event.is_set():
                    chunk = self._read_exact(proc.stdout, 8000)
                    if not chunk or len(chunk) < 8000:
                        break
                    samples = memoryview(chunk).cast("h")
                    rms = math.sqrt(sum(float(v) * v for v in samples) / max(1, len(samples)))
                    threshold = max(550.0, noise_floor * 3.2)
                    threshold = min(threshold, 8000.0)

                    if not in_speech:
                        if rms > threshold:
                            in_speech = True
                            buf = list(preroll_dq) + [chunk]
                            speech_chunks = 1
                            silence_chunks = 0
                        else:
                            preroll_dq.append(chunk)
                            noise_floor = min(3000.0, max(60.0, noise_floor * 0.98 + rms * 0.02))
                    else:
                        buf.append(chunk)
                        if rms < threshold * 0.8:
                            silence_chunks += 1
                        else:
                            speech_chunks += 1
                            silence_chunks = 0
                        total_chunks = len(buf)
                        if silence_chunks >= 3 or total_chunks >= 48:
                            dur_s = speech_chunks * 0.25
                            utterance_bytes = b"".join(buf)
                            in_speech = False
                            buf = []
                            if 1.2 <= dur_s <= 14.0 and not self.is_speaking.is_set():
                                self.inject_pcm_samples(utterance_bytes, priority=False)
                            preroll_dq.clear()
                proc.terminate()
            except Exception as e:
                self.error_log.append(f"capture loop error: {e}")
                time.sleep(3.0)

    def inject_pcm_samples(self, pcm: bytes, priority: bool = True) -> bool:
        if len(pcm) < 16000:
            return False
        item = (pcm, time.monotonic(), priority)
        try:
            self._utt_q.put_nowait(item)
            return True
        except queue.Full:
            if not priority:
                return False
            try:
                self._utt_q.get_nowait()
                self._utt_q.put_nowait(item)
                return True
            except Exception:
                return False

    def inject_wav_file(self, wav_path: str) -> bool:
        try:
            r = subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-loglevel",
                    "error",
                    "-i",
                    wav_path,
                    "-f",
                    "s16le",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-",
                ],
                capture_output=True,
                timeout=30,
                env=POLL_ENV,
            )
            if r.returncode != 0 or not r.stdout:
                return False
            return self.inject_pcm_samples(r.stdout)
        except Exception:
            return False

    def _stt_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                pcm, ts, priority = self._utt_q.get(timeout=0.5)
            except queue.Empty:
                continue
            if time.monotonic() - ts > 40.0 or self.stt is None:
                continue
            if self.is_speaking.is_set() and not priority:
                continue
            pcm_file = self.work_dir / f"seg-{uuid.uuid4().hex[:8]}.s16"
            pcm_file.write_bytes(pcm)
            try:
                res = self.stt.request({"pcm_path": str(pcm_file)}, timeout_s=75.0)
                text = clean_speech_text(res.get("text", "")) if res.get("ok") else ""
            except Exception as e:
                self.error_log.append(f"stt error: {e}")
                pcm_file.unlink(missing_ok=True)
                continue
            finally:
                pcm_file.unlink(missing_ok=True)
            if text:
                self.last_heard = text
                self.stt_count += 1
                self._record("heard", text)
                if self.on_speech is not None:
                    try:
                        self.on_speech(text, priority)
                    except TypeError:
                        self.on_speech(text)
                    except Exception:
                        pass

    def close(self) -> None:
        self.stop_event.set()
        if self.parec_proc is not None:
            try:
                self.parec_proc.terminate()
            except Exception:
                pass
        self._ptt_up(getattr(self.settings, "voice_input_mode", "xtest") != "xtest")
        if self.ptt is not None:
            self.ptt.close()
        for w in (self.tts, self.stt):
            if w is not None:
                w.stop()
        # Restore DayZ mic to original hardware source if it exists and still open
        if self.original_source_name:
            try:
                so_blocks = _pactl("list", "source-outputs")
                so_indices = parse_block_indices(
                    so_blocks, "Source Output #", 'application.name = "DayZ"'
                )
                sources = parse_short_id_name(_pactl("list", "short", "sources"))
                if self.original_source_name in sources.values():
                    for idx in so_indices:
                        _pactl("move-source-output", str(idx), self.original_source_name)
            except Exception:
                pass
        for mid in self.module_ids:
            try:
                _pactl("unload-module", str(mid))
            except Exception:
                pass
