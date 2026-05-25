"""
Outbox Worker — читает outbox_events и публикует в Redis Stream.

Запуск: py -m src.backend.db.outbox_worker

Алгоритм:
  1. fetch_pending_outbox(batch_size=50)
  2. Для каждого события — XADD в Redis Stream (ключ = aggregate_type)
  3. mark_outbox_processed(ids)
  4. Sleep(POLL_INTERVAL_SEC) и повторить

Гарантии:
  - Если Redis недоступен — события остаются непомеченными, будут повторены.
  - Если воркер упал после XADD но до UPDATE — событие будет опубликовано ещё раз
    (at-least-once). Consumer должен быть идемпотентен по event_id.
"""

from __future__ import annotations

import asyncio
import logging
import os

from dotenv import load_dotenv
from redis.asyncio.cluster import RedisCluster

from src.backend.db.repository import fetch_pending_outbox, mark_outbox_processed

load_dotenv()

log = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

POLL_INTERVAL_SEC = float(os.getenv("OUTBOX_POLL_SEC", "2"))
BATCH_SIZE        = int(os.getenv("OUTBOX_BATCH_SIZE", "50"))

# Используем тот же Redis-клиент что и consumer
REDIS_NODES_RAW = os.getenv("REDIS_NODES", "127.0.0.1:6381")
REDIS_PASSWORD  = os.getenv("REDIS_PASSWORD", "")


def _build_redis() -> RedisCluster:
    nodes = [
        {"host": h, "port": int(p)}
        for h, p in (n.split(":") for n in REDIS_NODES_RAW.split(","))
    ]
    return RedisCluster(
        startup_nodes=nodes,
        password=REDIS_PASSWORD or None,
        decode_responses=True,
        socket_timeout=10,
    )


async def run_worker() -> None:
    redis = _build_redis()
    log.info("Outbox worker started. poll=%.1fs batch=%d", POLL_INTERVAL_SEC, BATCH_SIZE)

    while True:
        try:
            events = await fetch_pending_outbox(BATCH_SIZE)
            if not events:
                await asyncio.sleep(POLL_INTERVAL_SEC)
                continue

            for ev in events:
                stream_key = f"outbox:{ev['aggregate_type']}"
                fields = {
                    "event_id":       str(ev["id"]),
                    "aggregate_type": ev["aggregate_type"],
                    "aggregate_id":   str(ev["aggregate_id"]),
                    "event_type":     ev["event_type"],
                    "payload":        str(ev["payload"]),
                    "created_at":     str(ev["created_at"]),
                }
                await redis.xadd(stream_key, fields)
                await mark_outbox_processed([str(ev["id"])])
                log.info("published event_id=%s type=%s", ev["id"], ev["event_type"])

        except Exception as exc:
            log.error("outbox worker error: %s", exc, exc_info=True)
            await asyncio.sleep(POLL_INTERVAL_SEC)
            continue

        await asyncio.sleep(POLL_INTERVAL_SEC)


if __name__ == "__main__":
    asyncio.run(run_worker())
