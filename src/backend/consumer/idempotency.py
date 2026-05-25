"""
Проверка идемпотентности (TZ 4.2).

Ключ в Redis: idempotent:{event_id}
TTL задаётся через IDEMPOTENCY_TTL (по умолчанию 24 ч.).

Логика:
  - Перед обработкой вызываем is_processed() — если True, пропускаем и XACK.
  - После успешной обработки вызываем mark_processed() — ставим флаг.
  - Значение "1" — символическое, нас интересует только факт наличия ключа.
"""

from redis.asyncio.cluster import RedisCluster

from .config import IDEMPOTENCY_TTL


async def try_claim(client: RedisCluster, event_id: str) -> bool:
    """
    Атомарно резервирует event_id для обработки через SET NX.
    Возвращает True — этот экземпляр должен обработать сообщение.
    Возвращает False — уже обработано (или сейчас обрабатывается другим).
    """
    result = await client.set(f"idempotent:{event_id}", "1", ex=IDEMPOTENCY_TTL, nx=True)
    return result is not None


async def release_claim(client: RedisCluster, event_id: str) -> None:
    """Снимает резервирование при ошибке — чтобы retry смог обработать сообщение."""
    await client.delete(f"idempotent:{event_id}")
