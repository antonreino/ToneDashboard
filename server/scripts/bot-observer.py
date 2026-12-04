#!/usr/bin/env python3
"""LaunchAgent entry point for the independent bot observer."""
import logging
import sys
from pathlib import Path

from dotenv import load_dotenv

APP_DIR = Path(__file__).resolve().parents[1]
load_dotenv(APP_DIR / ".env")
sys.path.insert(0, str(APP_DIR))

from bot_observer import POLL_SECONDS, run_forever


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_forever(POLL_SECONDS)
