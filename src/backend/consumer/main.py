"""
Точка входа Consumer-сервиса.

Запуск:
    python -m src.backend.consumer.main

или через Docker:
    CMD ["python", "-m", "src.backend.consumer.main"]
"""

import asyncio
import logging

from .consumer import Consumer
from src.backend.db.database import init_db


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(name)s — %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


async def _run() -> None:
    await init_db()
    consumer = Consumer()
    try:
        await consumer.run()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await consumer.stop()


if __name__ == "__main__":
    _setup_logging()
    asyncio.run(_run())
