"""
DLQ (Dead Letter Queue) и счётчик повторных попыток (TZ 4.3).

Retry-счётчик:
  - Ключ: retry:{stream}:{msg_id}
  - TTL: RETRY_KEY_TTL (по умолчанию 1 ч.) — автоочистка после истечения
  - increment_retry() возвращает новое значение счётчика

DLQ:
  - Если retry_count >= MAX_RETRIES — пишем сообщение в DLQ_STREAM
  - Сохраняем оригинальный stream, msg_id, текст ошибки и метку времени
  - После записи в DLQ вызывающий код должен XACK сообщение, чтобы убрать из PEL
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict

from redis.asyncio.cluster import RedisCluster

from .config import DLQ_STREAM, RETRY_KEY_TTL

log = logging.getLogger(__name__)


async def get_retry_count(client: RedisCluster, stream: str, msg_id: str) -> int:
    """Возвращает текущее число неудачных попыток обработки."""
    key = f"retry:{stream}:{msg_id}"
    val = await client.get(key)
    return int(val) if val else 0


async def increment_retry(client: RedisCluster, stream: str, msg_id: str) -> int:
    """Увеличивает счётчик на 1 и обновляет TTL. Возвращает новое значение."""
    key = f"retry:{stream}:{msg_id}"
    count = await client.incr(key)
    await client.expire(key, RETRY_KEY_TTL)
    return count


async def send_to_dlq(
    client: RedisCluster,
    original_stream: str,
    msg_id: str,
    data: Dict[str, Any],
    error: str,
) -> None:
    """
    Записывает сообщение в DLQ_STREAM с метаданными об ошибке.
    Вложенные dict/list сериализуются в JSON-строки для совместимости с XADD.
    """
    entry: Dict[str, str] = {
        "original_stream": original_stream,
        "original_msg_id": msg_id,
        "error":   error[:500],          # обрезаем слишком длинные трейсбеки
        "dlq_ts":  str(int(time.time())),
    }
    # Добавляем оригинальные поля — вложенные структуры → JSON
    for k, v in data.items():
        entry[k] = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)

    try:
        await client.xadd(DLQ_STREAM, entry)
        log.error(
            "DLQ ← msg_id=%s stream=%s error=%s",
            msg_id, original_stream, error[:120],
        )
    except Exception as exc:
        log.error("DLQ xadd failed: %s", exc)
