"""
Main Execution Entrypoint for Secret Trading: Autonomous Institutional Order Flow Terminal.
Supports GUI Mode (CustomTkinter) and Headless Autonomous Mode (for VPS / CLI deployment).
"""

from __future__ import annotations
import argparse
import asyncio
import logging
import signal
import sys
from pathlib import Path

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import AppSettings
from core_engine import CoreTradingEngine

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("SecretTrading.Launcher")


async def run_headless(settings: AppSettings) -> None:
    """Run bot headlessly in terminal (ideal for Windows/Linux VPS deployment)."""
    logger.info("Starting Secret Trading in HEADLESS mode...")
    engine = CoreTradingEngine(
        settings=settings,
        brain_memory_path=PROJECT_ROOT / "config" / "brain_memory.json",
    )

    stop_event = asyncio.Event()

    def _sig_handler(*_):
        logger.info("Shutdown signal received...")
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _sig_handler)
        except (AttributeError, ValueError):
            pass

    try:
        await engine.start()
        logger.info(
            f"Autonomous Secret Trading running. Streaming: {settings.exchange.crypto_symbol} -> "
            f"Executing: {settings.exchange.mt5_symbol} on MT5 Account: {settings.mt5.login}"
        )
        while not stop_event.is_set():
            await asyncio.sleep(1.0)
    finally:
        await engine.stop()
        logger.info("Headless Secret Trading shut down cleanly.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Secret Trading — Autonomous Institutional Order Flow Terminal"
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run without GUI in background terminal mode (for VPS or automated servers)",
    )
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Custom path to user_settings.json",
    )
    parser.add_argument(
        "--simulation",
        action="store_true",
        help="Force simulation / paper-trading mode regardless of saved settings",
    )

    args = parser.parse_args()
    settings = AppSettings.load_from_file(args.config)

    if args.simulation:
        settings.mt5.simulation_mode = True

    if args.headless:
        try:
            asyncio.run(run_headless(settings))
        except KeyboardInterrupt:
            logger.info("Exiting on KeyboardInterrupt.")
    else:
        # Launch CustomTkinter GUI
        try:
            from gui.app import SecretTradingApp
            app = SecretTradingApp(settings_path=args.config)
            app.mainloop()
        except Exception as e:
            logger.error(f"Failed to start GUI ({e}). Falling back to headless mode...")
            asyncio.run(run_headless(settings))


if __name__ == "__main__":
    main()
