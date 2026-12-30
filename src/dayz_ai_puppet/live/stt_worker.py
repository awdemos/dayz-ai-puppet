"""Persistent CPU Whisper STT worker (run with /usr/bin/python3 that has openai-whisper)."""

import argparse
import json
import os
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "4")
os.environ.setdefault("MKL_NUM_THREADS", "4")

import numpy as np
import torch
import whisper

torch.set_num_threads(int(os.environ.get("PULSE_STT_THREADS", "4")))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="tiny")
    ap.add_argument("--ready-file", required=True)
    args = ap.parse_args()

    model = whisper.load_model(args.model, device="cpu", download_root="/var/home/a/.cache/whisper")
    Path(args.ready_file).write_text("ready")

    import sys

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        resp_path = Path(req["resp_path"])
        pcm_path = Path(req["pcm_path"])
        try:
            raw = pcm_path.read_bytes()
            audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            result = model.transcribe(
                audio,
                language="en",
                fp16=False,
                temperature=0,
                condition_on_previous_text=False,
                without_timestamps=True,
                no_speech_threshold=0.45,
                logprob_threshold=-0.8,
                compression_ratio_threshold=2.1,
            )
            parts = []
            for seg in result.get("segments", []):
                if seg.get("no_speech_prob", 0.0) < 0.5 and seg.get("avg_logprob", -1.0) > -0.75:
                    t = (seg.get("text") or "").strip()
                    if t:
                        parts.append(t)
            text = " ".join(parts).strip()
            tmp = resp_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"ok": True, "text": text}))
            tmp.replace(resp_path)
        except Exception as e:
            tmp = resp_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"ok": False, "error": str(e)}))
            tmp.replace(resp_path)
        finally:
            pcm_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
