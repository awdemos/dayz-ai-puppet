"""CLI entry point for the refactored live DayZ puppet runtime."""

from __future__ import annotations

import argparse
import logging
import os
import signal

from dotenv import load_dotenv

from dayz_ai_puppet.config import Settings
from dayz_ai_puppet.live.supervisor import LiveRuntime


def main() -> None:
    ap = argparse.ArgumentParser(description="DayZ AI Puppet live survival and voice runtime")
    ap.add_argument(
        "--duration", type=float, default=0.0, help="Run N seconds (0 = run until stopped)"
    )
    ap.add_argument("--no-voice", action="store_true", help="Disable voice chat loop")
    ap.add_argument("--tick-rate", type=float, default=None)
    ap.add_argument("--env-file", default="")
    args = ap.parse_args()

    if args.env_file and os.path.exists(args.env_file):
        load_dotenv(args.env_file, override=False)

    settings = Settings()
    if args.no_voice:
        settings.voice_enabled = False
    if args.tick_rate is not None:
        settings.live_tick_s = args.tick_rate
    if not settings.planner_base_url:
        settings.planner_base_url = "http://192.168.2.9:8331/v1"

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    runtime = LiveRuntime(settings, duration_s=args.duration)

    def _sig(signum, frame):
        runtime.stop()

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)
    runtime.run()


if __name__ == "__main__":
    main()
