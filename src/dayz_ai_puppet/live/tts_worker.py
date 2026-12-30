"""Persistent Piper TTS subprocess worker (run with the piper-venv python)."""

import argparse
import json
import time
import wave
from pathlib import Path

from piper import PiperVoice


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--ready-file", required=True)
    args = ap.parse_args()

    voice = PiperVoice.load(args.model)
    Path(args.ready_file).write_text("ready")

    for line in __import__("sys").stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            wav_path = Path(req["wav_path"])
            resp_path = Path(req["resp_path"])
            t0 = time.time()
            with wave.open(str(wav_path), "wb") as wf:
                voice.synthesize_wav(req["text"], wf)
            dur = time.time() - t0
            tmp = resp_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"ok": True, "duration_s": dur, "wall_s": round(time.time() - t0, 2)})
            )
            tmp.replace(resp_path)
        except Exception as e:
            try:
                resp_path.write_text(json.dumps({"ok": False, "error": str(e)}))
            except Exception:
                pass


if __name__ == "__main__":
    main()
