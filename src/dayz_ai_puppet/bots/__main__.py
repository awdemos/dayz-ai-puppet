"""CLI entry point for multi-bot runtime: python -m dayz_ai_puppet.bots."""

from __future__ import annotations

import logging
import signal

from dotenv import load_dotenv

from dayz_ai_puppet.bots.runtime import BotSupervisor
from dayz_ai_puppet.config import Settings


def main() -> None:
    load_dotenv(override=False)
    settings = Settings()
    if not settings.planner_base_url:
        settings.planner_base_url = "http://192.168.2.9:8331/v1"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    supervisor = BotSupervisor(settings)

    def _sig(signum, frame):
        supervisor.stop()

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)
    supervisor.run()


if __name__ == "__main__":
    main()
