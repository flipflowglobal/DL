"""
DL_SYSTEM/main.py — Standalone runner for the DL_SYSTEM orchestrator.

Runs one cycle every ``DL_CYCLE_INTERVAL`` seconds (default 600). A failing
cycle is logged and the loop continues. Ctrl-C / SIGTERM stops it cleanly.
"""

import logging
import os
import signal
import sys
import threading

# Ensure the repo root is on the path so DL_SYSTEM is importable as a package
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from DL_SYSTEM.core.config_loader import Config  # noqa: E402
from DL_SYSTEM.core.orchestrator import Orchestrator  # noqa: E402

logger = logging.getLogger("dl_system.main")


def run_loop(orchestrator: Orchestrator, interval: float, stop: threading.Event) -> None:
    """Run orchestrator cycles until *stop* is set."""
    while not stop.is_set():
        try:
            orchestrator.run_cycle()
        except Exception:  # noqa: BLE001 — one bad cycle must not end the loop
            logger.exception("DL_SYSTEM cycle failed")
        stop.wait(interval)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    stop_event = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop_event.set())
    try:
        run_loop(Orchestrator(), float(Config.CYCLE_INTERVAL), stop_event)
    except KeyboardInterrupt:
        stop_event.set()
