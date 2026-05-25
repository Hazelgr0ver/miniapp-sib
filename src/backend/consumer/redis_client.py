"""
Асинхронный Redis Cluster клиент для Consumer.

Использует ту же стратегию address_remap, что и Ingress publisher:
  - Redis внутри Docker анонсирует внутренние IP (172.19.0.x:6379)
  - Consumer запущен на хосте и должен ходить через 127.0.0.1:638x
  - _build_address_remap() синхронно опрашивает каждый узел через CLUSTER NODES,
    находит запись с флагом 'myself' и строит маппинг internal→external
"""

from __future__ import annotations

import logging
import os
from typing import Optional

import redis as redis_sync
from redis.asyncio.cluster import RedisCluster
from redis.asyncio.cluster import NodesManager
from redis.cluster import ClusterNode
from redis.exceptions import DataError

from .config import REDIS_NODES, REDIS_PASSWORD

log = logging.getLogger(__name__)


def _patch_redis_cluster() -> None:
    """
    Патч для redis-py в Docker-окружении.


    Проблема: При `cluster-announce-hostname` без `cluster-announce-ip` Redis
    иногда возвращает MOVED с пустым адресом `:0`. redis-py не применяет
    address_remap в _update_moved_slots, что вызывает DataError или MovedError.

    Патчи применяются только если соответствующие атрибуты существуют
    (защита от изменений внутреннего API redis-py).
    """
    # --- патч 1: применяем address_remap к MOVED редиректам ---
    if hasattr(NodesManager, '_update_moved_slots'):
        _orig_update = NodesManager._update_moved_slots

        def _patched_update(self: NodesManager) -> None:
            e = self._moved_exception
            if e is not None and self.address_remap is not None:
                remapped = self.address_remap((e.host, int(e.port)))
                log.debug("MOVED remap: %s:%s → %s:%s", e.host, e.port, remapped[0], remapped[1])
                e.host, e.port = remapped[0], int(remapped[1])
            _orig_update(self)

        NodesManager._update_moved_slots = _patched_update

    # --- патч 2: перехватываем DataError/MovedError от пустого MOVED (:0) ---
    from redis.exceptions import MovedError
    _orig_exec = RedisCluster.execute_command

    async def _patched_exec(self: RedisCluster, *args, **kwargs):
        try:
            return await _orig_exec(self, *args, **kwargs)
        except (DataError, MovedError) as exc:
            exc_str = str(exc)
            # DataError: "get_node requires..." или MovedError с port=0 (hostname:0)
            is_empty_moved = (
                "get_node requires" in exc_str
                or (isinstance(exc, MovedError) and ":0" in exc_str)
            )
            if is_empty_moved:
                log.warning("MOVED с пустым адресом — реинициализируем кластер")
                self._initialize = True
                if hasattr(self, 'nodes_manager'):
                    nm = self.nodes_manager
                    if hasattr(nm, '_moved_exception'):
                        nm._moved_exception = None
                return await _orig_exec(self, *args, **kwargs)
            raise

    RedisCluster.execute_command = _patched_exec


_patch_redis_cluster()

_client: Optional[RedisCluster] = None


def _parse_nodes(nodes_str: str) -> list[ClusterNode]:
    """Парсит "host:port,..." → список ClusterNode."""
    result = []
    for part in nodes_str.split(","):
        part = part.strip()
        if not part:
            continue
        host, port = part.rsplit(":", 1)
        result.append(ClusterNode(host=host, port=int(port)))
    return result


def _build_address_remap(nodes_str: str, password: str) -> dict[tuple, tuple]:
    """
    Синхронно опрашивает каждый startup-узел через CLUSTER NODES и строит
    маппинг {(internal_host, port): (external_host, port)}.

    В продакшне Redis анонсирует публичные IP — маппинг будет пустым/тривиальным.
    """
    remap: dict[tuple, tuple] = {}
    for part in nodes_str.split(","):
        part = part.strip()
        if not part:
            continue
        ext_host, ext_port_str = part.rsplit(":", 1)
        ext_port = int(ext_port_str)
        try:
            r = redis_sync.Redis(
                host=ext_host, port=ext_port,
                password=password or None,
                socket_connect_timeout=2, socket_timeout=2,
                decode_responses=True,
            )
            nodes_info = r.execute_command("CLUSTER NODES")
            for addr_str, info in nodes_info.items():
                if "myself" in info.get("flags", ""):
                    int_host, int_port_str = addr_str.rsplit(":", 1)
                    remap[(int_host, int(int_port_str))] = (ext_host, ext_port)
                    log.debug("remap %s:%s → %s:%s", int_host, int_port_str, ext_host, ext_port)
                    break
            r.close()
        except Exception as exc:
            log.warning("address_remap: не удалось опросить %s:%s — %s", ext_host, ext_port, exc)
    return remap


async def get_client() -> RedisCluster:
    """
    Возвращает shared async RedisCluster клиент (lazy init).
    Потокобезопасен внутри одного event loop (asyncio).
    """
    global _client
    if _client is not None:
        return _client

    remap = _build_address_remap(REDIS_NODES, REDIS_PASSWORD)
    startup_nodes = _parse_nodes(REDIS_NODES)

    log.info("Подключаемся к Redis Cluster: %s", REDIS_NODES)
    log.info("address_remap: %s", remap)

    _client = RedisCluster(
        startup_nodes=startup_nodes,
        password=REDIS_PASSWORD or None,
        decode_responses=True,
        socket_connect_timeout=3,
        # socket_timeout должен быть > BLOCK_MS (5 сек), иначе XREADGROUP BLOCK
        
        # завершается таймаутом раньше, чем Redis отвечает "нет новых сообщений".
        socket_timeout=10,
        address_remap=lambda addr: remap.get(addr, addr),
    )
    return _client
