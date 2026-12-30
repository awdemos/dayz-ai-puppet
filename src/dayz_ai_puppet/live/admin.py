"""Loopback-only local HTTP admin API for live status and voice test triggers."""

from __future__ import annotations

import json
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


class AdminServer:
    def __init__(self, port: int, get_status, on_say, on_prompt, on_test_player) -> None:
        self.port = port
        self.get_status = get_status
        self.on_say = on_say
        self.on_prompt = on_prompt
        self.on_test_player = on_test_player
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None

    def start(self) -> int:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _send_json(self, code: int, data: dict[str, Any]) -> None:
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                if self.path.startswith("/status"):
                    self._send_json(200, outer.get_status())
                else:
                    self._send_json(404, {"ok": False, "error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    self._send_json(400, {"ok": False, "error": "invalid json"})
                    return

                if self.path == "/speak":
                    text = str(data.get("text", "")).strip()
                    prompt = str(data.get("prompt", "")).strip()
                    if text:
                        outer.on_say(text)
                        self._send_json(200, {"ok": True, "queued": "say"})
                    elif prompt:
                        outer.on_prompt(prompt)
                        self._send_json(200, {"ok": True, "queued": "prompt"})
                    else:
                        self._send_json(400, {"ok": False, "error": "text or prompt required"})
                    return

                if self.path == "/test_player_voice":
                    text = str(data.get("text", "")).strip()
                    if not text:
                        self._send_json(400, {"ok": False, "error": "text required"})
                        return
                    try:
                        ok = outer.on_test_player(text)
                    except Exception as exc:
                        self._send_json(500, {"ok": False, "error": str(exc)})
                        return
                    self._send_json(200 if ok else 500, {"ok": ok})
                    return

                self._send_json(404, {"ok": False, "error": "not found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]
        return self.port

    def stop(self) -> None:
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()


def synth_test_player_wav(text: str, voice_model: str, out_dir: Path) -> str:
    """Synthesize a test player utterance in a different voice to feed into STT."""
    piper_bin = Path("/var/home/a/.tmp/opencode/piper-venv/bin/piper")
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"test-player-{uuid.uuid4().hex[:8]}.wav"
    r = subprocess.run(
        [str(piper_bin), "--model", voice_model, "--output_file", str(out)],
        input=text.encode("utf-8"),
        capture_output=True,
        timeout=60,
    )
    if r.returncode != 0 or not out.exists():
        raise RuntimeError(f"test player tts failed: {r.stderr.decode(errors='replace')[-200:]}")
    return str(out)
