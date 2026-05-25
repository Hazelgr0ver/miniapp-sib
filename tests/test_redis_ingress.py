"""
Тесты связи Ingress ↔ Redis.

Проверяем что события от Ingress реально попадают в Redis Streams,
и что данные в стриме соответствуют тому что отправил клиент.

Запуск:
    $env:PYTHONPATH = "."
    python -m pytest tests/test_redis_ingress.py -v

Требования:
    1. Redis кластер запущен:  docker compose up -d redis-1 redis-2 redis-3
    2. Ingress запущен:        uvicorn src.backend.ingress.app.main:app --port 8000 --reload
    3. .env содержит REDIS_NODES, REDIS_PASSWORD, STREAM_HTTP_INCOMING, STREAM_WS_INCOMING
"""

import json
import os
import sys
import time

import pytest
import redis as redis_lib
from redis.cluster import RedisCluster
import requests
from dotenv import load_dotenv

# Загружаем .env ДО импорта publisher (он читает env в get_client)
load_dotenv()
sys.path.insert(0, os.path.abspath("."))
from src.backend.ingress.app.services.publisher import _build_address_remap, _parse_nodes

# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------

INGRESS     = os.getenv("INGRESS_URL",          "http://localhost:8000")
REDIS_NODES = os.getenv("REDIS_NODES",          "127.0.0.1:6381,127.0.0.1:6382,127.0.0.1:6383")
REDIS_PASS  = os.getenv("REDIS_PASSWORD",       "")
STREAM_HTTP = os.getenv("STREAM_HTTP_INCOMING", "{incoming}:http")
STREAM_WS   = os.getenv("STREAM_WS_INCOMING",   "{incoming}:ws")
TIMEOUT     = 5


# ---------------------------------------------------------------------------
# Клиенты Redis
# ---------------------------------------------------------------------------

def _redis_node() -> redis_lib.Redis:
    """Прямое подключение к одному узлу — только для CLUSTER INFO/NODES/PING."""
    host, port = REDIS_NODES.split(",")[0].rsplit(":", 1)
    return redis_lib.Redis(
        host=host, port=int(port),
        password=REDIS_PASS or None,
        decode_responses=True,
        socket_connect_timeout=3,
        socket_timeout=3,
    )


def _redis_cluster() -> RedisCluster:
    """Кластерный клиент с address_remap — для XADD/XLEN/XRANGE/DEL."""
    nodes = _parse_nodes(REDIS_NODES)
    remap = _build_address_remap(REDIS_NODES)
    return RedisCluster(
        startup_nodes=nodes,
        password=REDIS_PASS or None,
        decode_responses=True,
        skip_full_coverage_check=True,
        socket_connect_timeout=3,
        socket_timeout=3,
        address_remap=lambda addr: remap.get(addr, addr),
    )


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------

def _ingress_up() -> bool:
    try:
        return requests.get(f"{INGRESS}/health", timeout=2).status_code == 200
    except requests.exceptions.ConnectionError:
        return False


def _redis_up() -> bool:
    try:
        return _redis_node().ping()
    except Exception:
        return False


def _cluster_up() -> bool:
    try:
        _redis_cluster().ping()
        return True
    except Exception:
        return False


def login(user_id: str = "redis_test_user") -> str:
    r = requests.post(
        f"{INGRESS}/auth/login",
        json={"user_id": user_id, "password": "pass"},
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    return r.json()["token"]


def publish_http(token: str, route: str = "/test", payload: dict | None = None) -> dict:
    r = requests.post(
        f"{INGRESS}/api/events/http",
        json={
            "event_type": "user_action",
            "route": route,
            "method": "POST",
            "payload": payload or {},
        },
        headers={"Authorization": f"Bearer {token}"},
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    return r.json()


def stream_last_entry(stream: str) -> dict | None:
    """Возвращает последнюю запись из стрима в виде словаря field→value."""
    rc = _redis_cluster()
    entries = rc.xrevrange(stream, count=1)
    if not entries:
        return None
    _entry_id, fields = entries[0]
    return fields


# ---------------------------------------------------------------------------
# Пропуск если сервисы не запущены
# ---------------------------------------------------------------------------

skip_no_ingress = pytest.mark.skipif(not _ingress_up(),  reason="Ingress не запущен")
skip_no_redis   = pytest.mark.skipif(not _redis_up(),    reason="Redis недоступен")
skip_no_cluster = pytest.mark.skipif(not _cluster_up(), reason="Redis Cluster недоступен")


# ---------------------------------------------------------------------------
# 1. Доступность Redis
# ---------------------------------------------------------------------------

class TestRedisAvailability:
    """Базовые проверки — Redis жив и кластер здоров."""

    @skip_no_redis
    def test_ping(self):
        """Redis отвечает на PING."""
        assert _redis_node().ping() is True

    @skip_no_redis
    def test_cluster_ok(self):
        """Кластер в статусе ok и все 16384 слота назначены."""
        info = _redis_node().execute_command("CLUSTER INFO")
        # redis-py 5.x возвращает dict
        assert info["cluster_state"] == "ok"
        assert int(info["cluster_slots_assigned"]) == 16384

    @skip_no_redis
    def test_cluster_nodes_count(self):
        """В кластере ровно 3 мастер-узла."""
        nodes = _redis_node().execute_command("CLUSTER NODES")
        masters = [n for n in nodes.values() if "master" in n.get("flags", "") and "slave" not in n.get("flags", "")]
        assert len(masters) == 3

    @skip_no_redis
    def test_auth_required(self):
        """Без пароля Redis отказывает."""
        host, port = REDIS_NODES.split(",")[0].rsplit(":", 1)
        r_noauth = redis_lib.Redis(host=host, port=int(port), decode_responses=True, socket_timeout=2)
        with pytest.raises(redis_lib.exceptions.AuthenticationError):
            r_noauth.ping()


# ---------------------------------------------------------------------------
# 2. Прямая запись в стрим (минуя Ingress)
# ---------------------------------------------------------------------------

class TestDirectXADD:
    """Проверяем что можем писать и читать из стрима напрямую через redis-py."""

    @skip_no_cluster
    def test_xadd_and_xlen(self):
        """XADD увеличивает длину стрима."""
        rc = _redis_cluster()
        stream = "{incoming}:direct_test"
        before = rc.xlen(stream) if rc.exists(stream) else 0
        rc.xadd(stream, {"field": "value", "ts": str(int(time.time()))})
        assert rc.xlen(stream) == before + 1

    @skip_no_cluster
    def test_xadd_returns_id(self):
        """XADD возвращает ID в формате timestamp-sequence."""
        rc = _redis_cluster()
        entry_id = rc.xadd("{incoming}:direct_test", {"x": "1"})
        assert "-" in entry_id

    @skip_no_cluster
    def test_xrange_reads_written_data(self):
        """Записанные поля читаются через XRANGE."""
        rc = _redis_cluster()
        stream = "{incoming}:direct_test"
        unique = f"marker_{int(time.time() * 1000)}"
        rc.xadd(stream, {"marker": unique, "nested": json.dumps({"a": 1})})
        entries = rc.xrange(stream, "-", "+")
        found = any(e[1].get("marker") == unique for e in entries)
        assert found, "Записанный маркер не найден в стриме"

    @skip_no_cluster
    def test_cleanup(self):
        """Тестовый стрим очищается командой DEL."""
        rc = _redis_cluster()
        rc.delete("{incoming}:direct_test")
        assert not rc.exists("{incoming}:direct_test")


# ---------------------------------------------------------------------------
# 3. Ingress → Redis: событие попадает в стрим
# ---------------------------------------------------------------------------

class TestIngressToRedis:
    """Отправляем событие через Ingress и проверяем что оно в Redis."""

    @skip_no_ingress
    @skip_no_cluster
    def test_status_queued(self):
        """Ответ Ingress содержит status=queued (не dry_run)."""
        token = login()
        ack = publish_http(token)
        assert ack["status"] == "queued", f"Ожидали queued, получили: {ack['status']}"

    @skip_no_ingress
    @skip_no_cluster
    def test_event_appears_in_stream(self):
        """После публикации стрим увеличивается на 1 запись."""
        rc = _redis_cluster()
        before = rc.xlen(STREAM_HTTP) if rc.exists(STREAM_HTTP) else 0
        token = login()
        publish_http(token)
        assert rc.xlen(STREAM_HTTP) == before + 1

    @skip_no_ingress
    @skip_no_cluster
    def test_event_id_matches(self):
        """event_id из ответа Ingress совпадает с event_id в стриме."""
        token = login()
        ack = publish_http(token, route="/check_id")
        event_id = ack["event_id"]

        rc = _redis_cluster()
        entries = rc.xrevrange(STREAM_HTTP, count=10)
        found = any(fields.get("event_id") == event_id for _, fields in entries)
        assert found, f"event_id={event_id} не найден в стриме"

    @skip_no_ingress
    @skip_no_cluster
    def test_stream_payload_fields(self):
        """В записи стрима присутствуют все обязательные поля."""
        token = login()
        publish_http(token, route="/check_fields", payload={"symbol": "BTCUSDT", "qty": 0.5})

        entry = stream_last_entry(STREAM_HTTP)
        assert entry is not None

        required = {"event_id", "event_type", "user_id", "route", "method", "payload", "auth", "ts", "trace_id"}
        missing = required - entry.keys()
        assert not missing, f"Отсутствуют поля: {missing}"

    @skip_no_ingress
    @skip_no_cluster
    def test_payload_is_valid_json(self):
        """Поле payload в стриме является валидным JSON-строкой."""
        token = login()
        publish_http(token, payload={"key": "value", "nested": {"a": 1}})

        entry = stream_last_entry(STREAM_HTTP)
        payload = json.loads(entry["payload"])
        assert payload["key"] == "value"

    @skip_no_ingress
    @skip_no_cluster
    def test_user_id_from_jwt(self):
        """user_id в стриме совпадает с тем что был в JWT при логине."""
        uid = f"user_{int(time.time())}"
        token = login(user_id=uid)
        publish_http(token)

        entry = stream_last_entry(STREAM_HTTP)
        assert entry["user_id"] == uid

    @skip_no_ingress
    @skip_no_cluster
    def test_route_saved_correctly(self):
        """Маршрут из запроса сохраняется в стриме без изменений."""
        token = login()
        unique_route = f"/order/{int(time.time())}/confirm"
        publish_http(token, route=unique_route)

        entry = stream_last_entry(STREAM_HTTP)
        assert entry["route"] == unique_route

    @skip_no_ingress
    @skip_no_cluster
    def test_multiple_events_accumulate(self):
        """5 событий подряд — все 5 попадают в стрим."""
        rc = _redis_cluster()
        before = rc.xlen(STREAM_HTTP) if rc.exists(STREAM_HTTP) else 0
        token = login()
        for i in range(5):
            publish_http(token, route=f"/batch/{i}")
        assert rc.xlen(STREAM_HTTP) == before + 5


# ---------------------------------------------------------------------------
# 4. Правильный стрим
# ---------------------------------------------------------------------------

class TestCorrectStream:
    """HTTP и WS события попадают в разные стримы."""

    @skip_no_ingress
    @skip_no_cluster
    def test_http_event_goes_to_http_stream(self):
        """HTTP событие идёт в STREAM_HTTP_INCOMING, не в WS."""
        rc = _redis_cluster()
        ws_before = rc.xlen(STREAM_WS) if rc.exists(STREAM_WS) else 0

        token = login()
        publish_http(token)

        ws_after = rc.xlen(STREAM_WS) if rc.exists(STREAM_WS) else 0
        assert ws_after == ws_before, "HTTP событие попало в WS стрим"

    @skip_no_ingress
    @skip_no_cluster
    def test_ack_contains_correct_stream_name(self):
        """Ответ Ingress содержит правильное имя стрима."""
        token = login()
        ack = publish_http(token)
        assert ack["stream"] == STREAM_HTTP
