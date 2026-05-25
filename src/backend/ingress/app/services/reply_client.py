"""
Reply client — async Redis для Ingress.

Ingress использует этот клиент для двух целей:
  1. Публикация запросов в Redis (XADD) — auth, query
  2. Ожидание ответа от Consumer (BLPOP) с таймаутом

Паттерн Request-Reply:
  Ingress:
    correlation_id = uuid4()
    XADD {incoming}:auth  {..., "correlation_id": correlation_id}
    ответ = BLPOP response:{correlation_id}  (timeout=REPLY_TIMEOUT_SEC)

  Consumer (auth_handler / query_handler):
    читает запрос из стрима
    выполняет бизнес-логику / запрос к БД
    LPUSH response:{correlation_id}  {json-ответ}
    EXPIRE response:{correlation_id} 30

Ключ response:{correlation_id} автоматически удаляется после BLPOP
или через 30 секунд по TTL.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from typing import Any, Dict, Optional

import redis as redis_sync
from redis.asyncio.cluster import RedisCluster, NodesManager
from redis.cluster import ClusterNode
from redis.exceptions import DataError, MovedError, RedisClusterException

log = logging.getLogger(__name__)

REDIS_NODES_STR  = os.getenv("REDIS_NODES",   "127.0.0.1:6381,127.0.0.1:6382,127.0.0.1:6383")
REDIS_PASSWORD   = os.getenv("REDIS_PASSWORD", "")
REPLY_TIMEOUT_SEC = int(os.getenv("REPLY_TIMEOUT_SEC", "8"))
REPLY_STREAM_MAXLEN = int(os.getenv("REPLY_STREAM_MAXLEN", "10000"))

_client: Optional[RedisCluster] = None


def _patch_cluster() -> None:
    """Патч redis-py: при пустом MOVED (':0') сбрасываем и переинициализируем кластер."""
    _orig_exec = RedisCluster.execute_command

    async def _patched_exec(self: RedisCluster, *args, **kwargs):
        try:
            return await _orig_exec(self, *args, **kwargs)
        except (DataError, MovedError) as exc:
            exc_str = str(exc)
            is_empty_moved = (
                "get_node requires" in exc_str
                or (isinstance(exc, MovedError) and ":0" in exc_str)
            )
            if is_empty_moved:
                log.warning("MOVED с пустым адресом — реинициализируем кластер ingress")
                self._initialize = True
                if hasattr(self, 'nodes_manager') and hasattr(self.nodes_manager, '_moved_exception'):
                    self.nodes_manager._moved_exception = None
                return await _orig_exec(self, *args, **kwargs)
            raise

    RedisCluster.execute_command = _patched_exec


_patch_cluster()


def _startup_nodes() -> list[ClusterNode]:
    return [
        ClusterNode(host=h, port=int(p))
        for h, p in (n.strip().rsplit(":", 1) for n in REDIS_NODES_STR.split(",") if n.strip())
    ]


def _build_address_remap(nodes_str: str, password: str) -> dict[tuple[str, int], tuple[str, int]]:
    """
    Строит remap internal->startup адресов через CLUSTER NODES.
    Помогает при неполных/нестабильных endpoint'ах в slot cache.
    """
    remap: dict[tuple[str, int], tuple[str, int]] = {}
    for part in nodes_str.split(","):
        part = part.strip()
        if not part:
            continue
        ext_host, ext_port_s = part.rsplit(":", 1)
        ext_port = int(ext_port_s)
        try:
            r = redis_sync.Redis(
                host=ext_host,
                port=ext_port,
                password=password or None,
                socket_connect_timeout=2,
                socket_timeout=2,
                decode_responses=True,
            )
            nodes_info = r.execute_command("CLUSTER NODES")
            for addr_str, info in nodes_info.items():
                if "myself" in info.get("flags", ""):
                    int_host, int_port_s = addr_str.rsplit(":", 1)
                    remap[(int_host, int(int_port_s))] = (ext_host, ext_port)
                    break
            r.close()
        except Exception as exc:
            log.warning("address_remap ingress: cannot probe %s:%s: %s", ext_host, ext_port, exc)
    return remap


async def get_async_client() -> RedisCluster:
    global _client
    if _client is None:
        startup_nodes = _startup_nodes()
        remap = _build_address_remap(REDIS_NODES_STR, REDIS_PASSWORD)
        last_exc: Exception | None = None

        for attempt in range(1, 6):
            try:
                client = RedisCluster(
                    startup_nodes=startup_nodes,
                    password=REDIS_PASSWORD or None,
                    decode_responses=True,
                    socket_connect_timeout=3,
                    socket_timeout=10,
                    address_remap=lambda addr: remap.get(addr, addr),
                )
                # Принудительная инициализация slot cache сейчас (а не в первом запросе).
                await client.execute_command("CLUSTER", "INFO")
                _client = client
                break
            except Exception as exc:
                last_exc = exc
                log.warning("RedisCluster init failed (attempt %s/5): %s", attempt, exc)
                await asyncio.sleep(min(attempt * 0.4, 2.0))

        if _client is None and last_exc is not None:
            raise last_exc
    return _client


async def close_async_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


async def request_reply(
    stream: str,
    payload: Dict[str, Any],
    timeout: int = REPLY_TIMEOUT_SEC,
) -> Optional[Dict[str, Any]]:
    """
    Публикует запрос в Redis Stream, ждёт ответа через BLPOP.

    Возвращает dict с ответом или None при таймауте.
    Бросает RuntimeError если Consumer вернул {"error": "..."}.
    """
    correlation_id = str(uuid.uuid4())
    response_key = f"response:{{{correlation_id}}}"  # хэш-тег для предсказуемого слота

    for attempt in range(2):
        try:
            client = await get_async_client()
            await client.xadd(
                stream,
                {**payload, "correlation_id": correlation_id},
                maxlen=REPLY_STREAM_MAXLEN,
                approximate=True,
            )
            break
        except (RedisClusterException, DataError, MovedError) as exc:
            log.warning("request_reply xadd failed (attempt %s/2): %s", attempt + 1, exc)
            await close_async_client()
            if attempt == 1:
                raise
            await asyncio.sleep(0.3)

    # Polling через lpop — BLPOP нестабилен в Redis Cluster (маршрутизация ключей)
    poll_interval = 0.05  # 50 мс
    elapsed = 0.0
    while elapsed < timeout:
        try:
            client = await get_async_client()
            raw = await client.lpop(response_key)
            if raw is not None:
                return json.loads(raw)
            await asyncio.sleep(poll_interval)
            elapsed += poll_interval
        except (RedisClusterException, DataError, MovedError) as exc:
            log.warning("request_reply lpop failed, reinit cluster client: %s", exc)
            await close_async_client()
            await asyncio.sleep(0.2)
            elapsed += poll_interval

    log.warning("request_reply timeout: stream=%s correlation_id=%s", stream, correlation_id)
    return None
