"""
Модуль публикации событий в Redis Streams.

Единственная точка входа для Ingress при работе с Redis.
Все роутеры вызывают только xadd() — больше ничего знать не нужно.

Подключение:
  - Читает REDIS_NODES из .env (формат: host:port,host:port,...)
  - Создаёт RedisCluster клиент при первом вызове (lazy init)
  - Один shared клиент на всё приложение (thread-safe)

Обрезка стримов:
  - TRIM_MAXLEN задаёт максимальное число сообщений в стриме
  - Используем MAXLEN ~ (приближённая обрезка, быстрее точной)
"""

import json
import logging
import os
from typing import Any, Dict

from redis.cluster import ClusterNode, RedisCluster
from redis.exceptions import RedisError

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Настройки из окружения
# ---------------------------------------------------------------------------

def _parse_nodes(nodes_str: str) -> list[ClusterNode]:
    """
    Парсит строку "host:port,host:port,..." в список ClusterNode
    (redis-py >= 5.0 требует ClusterNode, не словари)
    """
    result = []
    for part in nodes_str.split(","):
        part = part.strip()
        if not part:
            continue
        host, port = part.rsplit(":", 1)
        result.append(ClusterNode(host=host, port=int(port)))
    return result


REDIS_NODES_STR = os.getenv("REDIS_NODES", "127.0.0.1:6381,127.0.0.1:6382,127.0.0.1:6383")
REDIS_PASSWORD  = os.getenv("REDIS_PASSWORD", "")
TRIM_MAXLEN = int(os.getenv("TRIM_MAXLEN", "100000"))

# ---------------------------------------------------------------------------
# Singleton клиент
# ---------------------------------------------------------------------------

_client: RedisCluster | None = None


def _build_address_remap(nodes_str: str) -> dict[tuple, tuple]:
    """
    Динамически строит маппинг: внутренний Docker-IP → внешний хост:порт.

    Проблема: Redis в кластере анонсирует свои внутренние IP (172.19.0.x:6379),
    но Ingress запущен снаружи Docker и должен ходить через 127.0.0.1:638x.

    Решение: подключаемся к каждому startup-узлу по внешнему порту и спрашиваем
    `CLUSTER NODES` — из ответа узнаём его внутренний IP, строим маппинг.

    В продакшне Redis будет анонсировать реальные публичные IP — маппинг
    получится "IP → тот же IP", т.е. без изменений. Всё прозрачно.
    """
    import redis as redis_mod

    remap: dict[tuple, tuple] = {}
    for part in nodes_str.split(","):
        part = part.strip()
        if not part:
            continue
        ext_host, ext_port_str = part.rsplit(":", 1)
        ext_port = int(ext_port_str)
        try:
            # Прямое подключение к узлу (не кластер-клиент)
            r = redis_mod.Redis(
                host=ext_host, port=ext_port,
                password=os.getenv("REDIS_PASSWORD") or None,
                socket_connect_timeout=2, socket_timeout=2,
                decode_responses=True,
            )
            # CLUSTER NODES в redis-py 5.x → dict {internal_ip:port: {flags, ...}}
            # Запись с 'myself' в flags — это текущий узел
            nodes_info = r.execute_command("CLUSTER NODES")
            for addr_str, info in nodes_info.items():
                if "myself" in info.get("flags", ""):
                    int_host, int_port_str = addr_str.rsplit(":", 1)
                    remap[(int_host, int(int_port_str))] = (ext_host, ext_port)
                    log.debug("remap %s:%s → %s:%s", int_host, int_port_str, ext_host, ext_port)
                    break
            r.close()
        except Exception as exc:
            log.warning("remap: не удалось опросить %s:%s — %s", ext_host, ext_port, exc)
    return remap


def get_client() -> RedisCluster:
    """
    Возвращает shared RedisCluster клиент.
    Создаётся при первом вызове — env-переменные читаем здесь (после load_dotenv).

    address_remap решает проблему dev-окружения:
    Redis внутри Docker анонсирует свои Docker-IP (172.19.0.x:6379),
    но Ingress запущен на хосте и должен ходить через 127.0.0.1:638x.
    """
    global _client
    if _client is None:
        nodes_str = os.getenv("REDIS_NODES", "127.0.0.1:6381,127.0.0.1:6382,127.0.0.1:6383")
        password  = os.getenv("REDIS_PASSWORD", "")
        nodes     = _parse_nodes(nodes_str)
        remap     = _build_address_remap(nodes_str)
        log.info("Подключаемся к Redis Cluster: %s", nodes_str)
        log.info("address_remap: %s", remap)
        _client = RedisCluster(
            startup_nodes=nodes,
            password=password or None,
            decode_responses=True,
            socket_connect_timeout=3,
            socket_timeout=3,
            address_remap=lambda addr: remap.get(addr, addr),
        )
    return _client


# ---------------------------------------------------------------------------
# Публичный API
# ---------------------------------------------------------------------------

def xadd(stream: str, data: Dict[str, Any]) -> str | None:
    """
    Записывает словарь data в Redis Stream.

    Параметры:
        stream  — имя стрима, например "{incoming}:http"
        data    — словарь с полями события (все значения станут строками)

    Возвращает:
        ID записи Redis (строка вида "timestamp-sequence")
        или None если Redis недоступен (ошибка логируется, исключение НЕ бросается)

    Обрезка:
        MAXLEN ~ TRIM_MAXLEN — стрим не вырастет больше ~TRIM_MAXLEN записей
        Тильда (~) означает приближённую обрезку: быстро и не блокирует запись
    """
    # Redis хранит все значения как строки — вложенные объекты сериализуем в JSON
    str_data = {
        k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
        for k, v in data.items()
    }
    try:
        client = get_client()
        entry_id = client.xadd(
            stream,
            str_data,
            maxlen=TRIM_MAXLEN,
            approximate=True,   # MAXLEN ~
        )
        log.debug("XADD %s → %s", stream, entry_id)
        return entry_id
    except RedisError as exc:
        # Не ронять Ingress если Redis временно недоступен
        # Событие потеряно — логируем с уровнем ERROR для алертинга
        log.error("XADD failed stream=%s error=%s", stream, exc)
        return None
