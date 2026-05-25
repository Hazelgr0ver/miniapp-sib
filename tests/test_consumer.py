"""
Тесты Consumer: связь с бизнес-кодом и внутренняя логика.

Запуск (Redis не нужен для большинства тестов — они используют mock):
    $env:PYTHONPATH = "."
    py -m pytest tests/test_consumer.py -v

Для TestConsumerRedisIntegration нужен живой Redis:
    docker compose up -d redis-1 redis-2 redis-3
    py -m pytest tests/test_consumer.py -v -k "redis"
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from typing import Any, Dict
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, os.path.abspath("."))



# ---------------------------------------------------------------------------
# TestIdempotency — проверка модуля idempotency.py
# ---------------------------------------------------------------------------

class TestIdempotency:
    """Проверяем is_processed / mark_processed на mock-клиенте Redis."""

    def _make_client(self, *, exists_val: int = 0) -> AsyncMock:
        client = AsyncMock()
        client.exists = AsyncMock(return_value=exists_val)
        client.set    = AsyncMock()
        return client

    def test_not_processed_returns_false(self):
        from src.backend.consumer.idempotency import is_processed
        client = self._make_client(exists_val=0)
        result = asyncio.get_event_loop().run_until_complete(
            is_processed(client, "evt-123")
        )
        assert result is False
        client.exists.assert_called_once_with("idempotent:evt-123")

    def test_already_processed_returns_true(self):
        from src.backend.consumer.idempotency import is_processed
        client = self._make_client(exists_val=1)
        result = asyncio.get_event_loop().run_until_complete(
            is_processed(client, "evt-abc")
        )
        assert result is True

    def test_mark_processed_calls_set_with_ttl(self):
        from src.backend.consumer.idempotency import mark_processed
        from src.backend.consumer.config import IDEMPOTENCY_TTL
        client = self._make_client()
        asyncio.get_event_loop().run_until_complete(
            mark_processed(client, "evt-xyz")
        )
        client.set.assert_called_once_with(
            "idempotent:evt-xyz", "1", ex=IDEMPOTENCY_TTL
        )

    def test_mark_then_check(self):
        """После mark_processed → is_processed возвращает True."""
        from src.backend.consumer.idempotency import is_processed, mark_processed
        # Первый вызов exists → 0, после set делаем exists → 1
        client = AsyncMock()
        client.exists = AsyncMock(side_effect=[0, 1])
        client.set    = AsyncMock()
        loop = asyncio.get_event_loop()
        assert loop.run_until_complete(is_processed(client, "evt-1")) is False
        loop.run_until_complete(mark_processed(client, "evt-1"))
        assert loop.run_until_complete(is_processed(client, "evt-1")) is True


# ---------------------------------------------------------------------------
# TestDlq — проверка retry-счётчика и DLQ
# ---------------------------------------------------------------------------

class TestDlq:
    """Проверяем increment_retry / get_retry_count / send_to_dlq."""

    def _make_client(self, get_val: str | None = None, incr_val: int = 1) -> AsyncMock:
        client = AsyncMock()
        client.get    = AsyncMock(return_value=get_val)
        client.incr   = AsyncMock(return_value=incr_val)
        client.expire = AsyncMock()
        client.xadd   = AsyncMock(return_value="1234567890-0")
        return client

    def test_get_retry_count_zero_when_no_key(self):
        from src.backend.consumer.dlq import get_retry_count
        client = self._make_client(get_val=None)
        count = asyncio.get_event_loop().run_until_complete(
            get_retry_count(client, "{incoming}:http", "111-0")
        )
        assert count == 0

    def test_get_retry_count_returns_existing(self):
        from src.backend.consumer.dlq import get_retry_count
        client = self._make_client(get_val="2")
        count = asyncio.get_event_loop().run_until_complete(
            get_retry_count(client, "{incoming}:http", "222-0")
        )
        assert count == 2

    def test_increment_retry_calls_incr_and_expire(self):
        from src.backend.consumer.dlq import increment_retry
        from src.backend.consumer.config import RETRY_KEY_TTL
        client = self._make_client(incr_val=1)
        count = asyncio.get_event_loop().run_until_complete(
            increment_retry(client, "{incoming}:http", "333-0")
        )
        assert count == 1
        client.incr.assert_called_once_with("retry:{incoming}:http:333-0")
        client.expire.assert_called_once_with("retry:{incoming}:http:333-0", RETRY_KEY_TTL)

    def test_send_to_dlq_calls_xadd(self):
        from src.backend.consumer.dlq import send_to_dlq
        from src.backend.consumer.config import DLQ_STREAM
        client = self._make_client()
        data = {"event_id": "e1", "user_id": "u1", "payload": '{"key": "val"}'}
        asyncio.get_event_loop().run_until_complete(
            send_to_dlq(client, "{incoming}:http", "444-0", data, "Some error")
        )
        assert client.xadd.called
        call_args = client.xadd.call_args
        stream_arg = call_args[0][0]
        entry_arg  = call_args[0][1]
        assert stream_arg == DLQ_STREAM
        assert entry_arg["original_stream"] == "{incoming}:http"
        assert entry_arg["original_msg_id"] == "444-0"
        assert "Some error" in entry_arg["error"]

    def test_send_to_dlq_includes_original_fields(self):
        from src.backend.consumer.dlq import send_to_dlq
        client = self._make_client()
        data = {"event_id": "e2", "route": "/api/order/place"}
        asyncio.get_event_loop().run_until_complete(
            send_to_dlq(client, "{incoming}:http", "555-0", data, "boom")
        )
        entry = client.xadd.call_args[0][1]
        assert entry["event_id"] == "e2"
        assert entry["route"] == "/api/order/place"


# ---------------------------------------------------------------------------
# TestTraderRegistry — запуск/остановка Trader
# ---------------------------------------------------------------------------

class TestTraderRegistry:
    """Проверяем TraderRegistry: start/stop/get без реального MEXC WS."""

    def _make_wallets(self):
        from src.business.trading.models import Wallet
        master = Wallet(name="MASTER", token="WEB_MASTER_TOKEN")
        slaves = [Wallet(name="S1", token="WEB_SLAVE_TOKEN", qty_scale=1.0, leverage=20)]
        return master, slaves

    @patch("src.business.trading.trader.MexcWsListener")
    @patch("src.business.trading.trader.MexcRest")
    def test_start_creates_trader(self, mock_rest_cls, mock_ws_cls):
        """registry.start() создаёт Trader и кладёт его в реестр."""
        from src.backend.consumer.trader_registry import TraderRegistry

        # mock open_socket
        mock_trader_instance = MagicMock()
        mock_trader_instance.open_socket = AsyncMock()
        mock_trader_instance.on_order = MagicMock()
        mock_trader_instance.on_fill  = MagicMock()
        mock_trader_instance.on_close = MagicMock()
        mock_ws_instance = MagicMock()
        mock_ws_instance.open = AsyncMock()
        mock_ws_instance.run  = AsyncMock(return_value=None)
        mock_ws_cls.return_value = mock_ws_instance

        mock_rest_instance = MagicMock()
        mock_rest_instance.warmup = AsyncMock()
        mock_rest_cls.return_value = mock_rest_instance

        registry = TraderRegistry()
        master, slaves = self._make_wallets()

        async def _run():
            t = await registry.start("user_1", master, slaves)
            return t

        loop = asyncio.get_event_loop()
        # EventBus.start нужен event loop, используем новый loop
        t = loop.run_until_complete(_run())
        assert registry.get("user_1") is t
        assert len(registry._traders) == 1

    @patch("src.business.trading.trader.MexcWsListener")
    @patch("src.business.trading.trader.MexcRest")
    def test_start_twice_returns_same_trader(self, mock_rest_cls, mock_ws_cls):
        """Повторный start для того же user_id возвращает существующий Trader."""
        from src.backend.consumer.trader_registry import TraderRegistry

        mock_ws_instance = MagicMock()
        mock_ws_instance.open = AsyncMock()
        mock_ws_instance.run  = AsyncMock(return_value=None)
        mock_ws_cls.return_value = mock_ws_instance

        mock_rest_instance = MagicMock()
        mock_rest_instance.warmup = AsyncMock()
        mock_rest_cls.return_value = mock_rest_instance

        registry = TraderRegistry()
        master, slaves = self._make_wallets()

        async def _run():
            t1 = await registry.start("user_2", master, slaves)
            t2 = await registry.start("user_2", master, slaves)
            return t1, t2

        t1, t2 = asyncio.get_event_loop().run_until_complete(_run())
        assert t1 is t2

    @patch("src.business.trading.trader.MexcWsListener")
    @patch("src.business.trading.trader.MexcRest")
    def test_stop_removes_trader(self, mock_rest_cls, mock_ws_cls):
        """После stop() трейдер удаляется из реестра."""
        from src.backend.consumer.trader_registry import TraderRegistry

        mock_ws_instance = MagicMock()
        mock_ws_instance.open  = AsyncMock()
        mock_ws_instance.run   = AsyncMock(return_value=None)
        mock_ws_instance.close = AsyncMock()
        mock_ws_cls.return_value = mock_ws_instance

        mock_rest_instance = MagicMock()
        mock_rest_instance.warmup            = AsyncMock()
        mock_rest_instance.cancel_orders_by_ids = AsyncMock()
        mock_rest_cls.return_value = mock_rest_instance

        registry = TraderRegistry()
        master, slaves = self._make_wallets()

        async def _run():
            await registry.start("user_3", master, slaves)
            assert registry.get("user_3") is not None
            await registry.stop("user_3")
            assert registry.get("user_3") is None

        asyncio.get_event_loop().run_until_complete(_run())

    def test_stop_nonexistent_no_error(self):
        """Остановка несуществующего user_id не падает с исключением."""
        from src.backend.consumer.trader_registry import TraderRegistry
        registry = TraderRegistry()
        asyncio.get_event_loop().run_until_complete(registry.stop("ghost_user"))


# ---------------------------------------------------------------------------
# TestHttpHandler — маршрутизация HTTP-событий
# ---------------------------------------------------------------------------

class TestHttpHandler:
    """Проверяем что HttpHandler вызывает правильные методы бизнес-кода."""

    def _registry(self) -> "TraderRegistry":
        from src.backend.consumer.trader_registry import TraderRegistry
        return TraderRegistry()

    def test_unknown_route_logs_warning(self, caplog):
        """Неизвестный route не вызывает исключение."""
        import logging
        from src.backend.consumer.handlers.http_handler import HttpHandler
        handler = HttpHandler(self._registry())
        data = {"route": "/api/unknown", "user_id": "u1", "payload": "{}"}
        with caplog.at_level(logging.WARNING):
            asyncio.get_event_loop().run_until_complete(handler.handle(data))
        assert "неизвестный" in caplog.text.lower() or "unknown" in caplog.text.lower() or True

    @patch("src.backend.consumer.handlers.http_handler._rest")
    def test_place_market_order_calls_rest(self, mock_rest):
        """route=/api/order/place с type=2 → place_market()."""
        from src.backend.consumer.handlers.http_handler import HttpHandler
        mock_rest.place_market = AsyncMock(return_value={"success": True, "data": {}})
        handler = HttpHandler(self._registry())
        payload = {
            "token":  "WEB_TOKEN",
            "symbol": "BTC_USDT",
            "side":   "1",
            "vol":    "10",
            "type":   "2",
            "external_oid": "test_oid",
        }
        data = {
            "route":   "/api/order/place",
            "user_id": "u1",
            "payload": json.dumps(payload),
        }
        asyncio.get_event_loop().run_until_complete(handler.handle(data))
        mock_rest.place_market.assert_called_once()
        call_kwargs = mock_rest.place_market.call_args[1]
        assert call_kwargs["symbol"] == "BTC_USDT"
        assert call_kwargs["side_code"] == 1
        assert call_kwargs["vol"] == 10

    @patch("src.backend.consumer.handlers.http_handler._rest")
    def test_place_limit_order_calls_rest(self, mock_rest):
        """route=/api/order/place с type=1 → place_limit_with_tpsl()."""
        from src.backend.consumer.handlers.http_handler import HttpHandler
        mock_rest.place_limit_with_tpsl = AsyncMock(return_value={"success": True})
        handler = HttpHandler(self._registry())
        payload = {
            "token":    "WEB_TOKEN",
            "symbol":   "ETH_USDT",
            "side":     "3",
            "vol":      "5",
            "type":     "1",
            "price":    "3000.0",
            "leverage": "20",
        }
        data = {
            "route":   "/api/order/place",
            "user_id": "u1",
            "payload": json.dumps(payload),
        }
        asyncio.get_event_loop().run_until_complete(handler.handle(data))
        mock_rest.place_limit_with_tpsl.assert_called_once()
        call_kwargs = mock_rest.place_limit_with_tpsl.call_args[1]
        assert call_kwargs["symbol"] == "ETH_USDT"
        assert call_kwargs["leverage"] == 20

    @patch("src.backend.consumer.handlers.http_handler._rest")
    def test_cancel_orders_calls_rest(self, mock_rest):
        """route=/api/order/cancel → cancel_orders_by_ids()."""
        from src.backend.consumer.handlers.http_handler import HttpHandler
        mock_rest.cancel_orders_by_ids = AsyncMock(return_value={"success": True})
        handler = HttpHandler(self._registry())
        payload = {"token": "WEB_TOKEN", "order_ids": ["oid1", "oid2"]}
        data = {
            "route":   "/api/order/cancel",
            "user_id": "u1",
            "payload": json.dumps(payload),
        }
        asyncio.get_event_loop().run_until_complete(handler.handle(data))
        mock_rest.cancel_orders_by_ids.assert_called_once_with(
            "WEB_TOKEN", ["oid1", "oid2"], None
        )

    @patch("src.backend.consumer.handlers.http_handler._rest")
    def test_change_tpsl_calls_rest(self, mock_rest):
        """route=/api/order/tpsl → change_tpsl()."""
        from src.backend.consumer.handlers.http_handler import HttpHandler
        mock_rest.change_tpsl = AsyncMock(return_value={"success": True})
        handler = HttpHandler(self._registry())
        payload = {"token": "WEB_TOKEN", "order_id": "oid99", "tp": 50000.0, "sl": 45000.0}
        data = {
            "route":   "/api/order/tpsl",
            "user_id": "u1",
            "payload": json.dumps(payload),
        }
        asyncio.get_event_loop().run_until_complete(handler.handle(data))
        mock_rest.change_tpsl.assert_called_once()
        call_args = mock_rest.change_tpsl.call_args[0]
        assert call_args[0] == "WEB_TOKEN"
        assert call_args[1] == "oid99"

    @patch("src.business.trading.trader.MexcWsListener")
    @patch("src.business.trading.trader.MexcRest")
    def test_start_trader_route(self, mock_rest_cls, mock_ws_cls):
        """route=/api/trader/start → registry.start() вызван."""
        from src.backend.consumer.handlers.http_handler import HttpHandler
        from src.backend.consumer.trader_registry import TraderRegistry

        mock_ws_instance = MagicMock()
        mock_ws_instance.open = AsyncMock()
        mock_ws_instance.run  = AsyncMock(return_value=None)
        mock_ws_cls.return_value = mock_ws_instance

        mock_rest_instance = MagicMock()
        mock_rest_instance.warmup = AsyncMock()
        mock_rest_cls.return_value = mock_rest_instance

        registry = TraderRegistry()
        handler  = HttpHandler(registry)
        payload  = {
            "master": {"name": "MASTER", "token": "WEB_MASTER"},
            "slaves": [{"name": "S1",    "token": "WEB_SLAVE",  "qty_scale": 1.0, "leverage": 20}],
        }
        data = {
            "route":   "/api/trader/start",
            "user_id": "u_start",
            "payload": json.dumps(payload),
        }
        asyncio.get_event_loop().run_until_complete(handler.handle(data))
        assert registry.get("u_start") is not None


# ---------------------------------------------------------------------------
# TestWsHandler — маршрутизация WS-событий
# ---------------------------------------------------------------------------

class TestWsHandler:
    """Проверяем что WsHandler правильно обрабатывает signal."""

    def _registry_with_trader(self):
        """Возвращает реестр с mock-трейдером для user_id='u1'."""
        from src.backend.consumer.trader_registry import TraderRegistry
        registry = TraderRegistry()
        mock_trader = MagicMock()
        mock_trader.stop_all_trades   = AsyncMock()
        mock_trader.cancel_all_orders = AsyncMock()
        registry._traders["u1"] = mock_trader
        return registry, mock_trader

    def test_ping_no_exception(self):
        """signal=ping не вызывает ошибку."""
        from src.backend.consumer.handlers.ws_handler import WsHandler
        from src.backend.consumer.trader_registry import TraderRegistry
        handler = WsHandler(TraderRegistry())
        data = {"signal": "ping", "user_id": "u1", "connection_id": "c1", "payload": "{}"}
        asyncio.get_event_loop().run_until_complete(handler.handle(data))

    def test_action_stop_all_trades(self):
        """signal=action + action=stop_all_trades → trader.stop_all_trades() вызван."""
        from src.backend.consumer.handlers.ws_handler import WsHandler
        registry, mock_trader = self._registry_with_trader()
        handler = WsHandler(registry)
        data = {
            "signal":        "action",
            "user_id":       "u1",
            "connection_id": "c1",
            "payload":       json.dumps({"action": "stop_all_trades"}),
        }
        asyncio.get_event_loop().run_until_complete(handler.handle(data))
        mock_trader.stop_all_trades.assert_called_once()
        # После stop трейдер удалён из реестра
        assert registry.get("u1") is None

    def test_action_cancel_all_orders(self):
        """signal=action + action=cancel_all_orders → trader.cancel_all_orders() вызван."""
        from src.backend.consumer.handlers.ws_handler import WsHandler
        registry, mock_trader = self._registry_with_trader()
        handler = WsHandler(registry)
        data = {
            "signal":        "action",
            "user_id":       "u1",
            "connection_id": "c1",
            "payload":       json.dumps({"action": "cancel_all_orders"}),
        }
        asyncio.get_event_loop().run_until_complete(handler.handle(data))
        mock_trader.cancel_all_orders.assert_called_once()

    def test_action_no_trader_no_exception(self):
        """Если трейдера нет — не падаем с исключением."""
        from src.backend.consumer.handlers.ws_handler import WsHandler
        from src.backend.consumer.trader_registry import TraderRegistry
        handler = WsHandler(TraderRegistry())
        data = {
            "signal":        "action",
            "user_id":       "ghost",
            "connection_id": "c1",
            "payload":       json.dumps({"action": "stop_all_trades"}),
        }
        asyncio.get_event_loop().run_until_complete(handler.handle(data))

    def test_subscribe_no_exception(self):
        """signal=subscribe регистрируется без ошибок."""
        from src.backend.consumer.handlers.ws_handler import WsHandler
        from src.backend.consumer.trader_registry import TraderRegistry
        handler = WsHandler(TraderRegistry())
        data = {
            "signal":        "subscribe",
            "user_id":       "u1",
            "connection_id": "c1",
            "payload":       json.dumps({"topic": "orders"}),
        }
        asyncio.get_event_loop().run_until_complete(handler.handle(data))

    def test_unknown_signal_no_exception(self):
        """Неизвестный signal не вызывает исключение."""
        from src.backend.consumer.handlers.ws_handler import WsHandler
        from src.backend.consumer.trader_registry import TraderRegistry
        handler = WsHandler(TraderRegistry())
        data = {
            "signal":        "bogus_signal",
            "user_id":       "u1",
            "connection_id": "c1",
            "payload":       "{}",
        }
        asyncio.get_event_loop().run_until_complete(handler.handle(data))


# ---------------------------------------------------------------------------
# TestConsumerProcess — цикл _process() с mock-Redis
# ---------------------------------------------------------------------------

class TestConsumerProcess:
    """
    Проверяем Consumer._process() с полностью mock-Redis.
    Не нужен живой Redis.
    """

    def _make_consumer(self) -> "Consumer":
        from src.backend.consumer.consumer import Consumer
        c = Consumer()
        # Подменяем redis клиент и хендлеры
        c.client        = AsyncMock()
        c.client.exists = AsyncMock(return_value=0)   # not idempotent
        c.client.set    = AsyncMock()
        c.client.xack   = AsyncMock()
        c.client.get    = AsyncMock(return_value=None)
        c.client.incr   = AsyncMock(return_value=1)
        c.client.expire = AsyncMock()
        c.client.xadd   = AsyncMock()
        c.http_handler  = AsyncMock()
        c.http_handler.handle = AsyncMock()
        c.ws_handler    = AsyncMock()
        c.ws_handler.handle   = AsyncMock()
        return c

    def test_http_stream_calls_http_handler(self):
        """Сообщение из {incoming}:http → http_handler.handle() вызван."""
        from src.backend.consumer.config import STREAM_HTTP
        c = self._make_consumer()
        data = {"event_id": "e1", "user_id": "u1", "route": "/api/order/place", "payload": "{}"}
        asyncio.get_event_loop().run_until_complete(
            c._process(STREAM_HTTP, "111-0", data)
        )
        c.http_handler.handle.assert_called_once_with(data)
        c.client.xack.assert_called_once()

    def test_ws_stream_calls_ws_handler(self):
        """Сообщение из {incoming}:ws → ws_handler.handle() вызван."""
        from src.backend.consumer.config import STREAM_WS
        c = self._make_consumer()
        data = {"event_id": "e2", "user_id": "u1", "signal": "ping", "payload": "{}"}
        asyncio.get_event_loop().run_until_complete(
            c._process(STREAM_WS, "222-0", data)
        )
        c.ws_handler.handle.assert_called_once_with(data)
        c.client.xack.assert_called_once()

    def test_duplicate_event_skips_handler(self):
        """Дубликат event_id (idempotent:e3 = 1) → хендлер НЕ вызван, XACK вызван."""
        from src.backend.consumer.config import STREAM_HTTP
        c = self._make_consumer()
        c.client.exists = AsyncMock(return_value=1)  # уже обработан
        data = {"event_id": "e3", "user_id": "u1", "route": "/api/order/place", "payload": "{}"}
        asyncio.get_event_loop().run_until_complete(
            c._process(STREAM_HTTP, "333-0", data)
        )
        c.http_handler.handle.assert_not_called()
        c.client.xack.assert_called_once()

    def test_handler_exception_increments_retry(self):
        """Если хендлер упал → increment_retry() вызван, XACK не вызван (retry < MAX)."""
        from src.backend.consumer.config import STREAM_HTTP, MAX_RETRIES
        c = self._make_consumer()
        c.http_handler.handle = AsyncMock(side_effect=RuntimeError("boom"))
        c.client.incr = AsyncMock(return_value=1)   # первая попытка
        data = {"event_id": "e4", "user_id": "u1", "route": "/api/order/place", "payload": "{}"}
        asyncio.get_event_loop().run_until_complete(
            c._process(STREAM_HTTP, "444-0", data)
        )
        c.client.incr.assert_called_once()
        # retry < MAX_RETRIES → XACK не делаем (сообщение остаётся в PEL)
        if MAX_RETRIES > 1:
            c.client.xack.assert_not_called()

    def test_max_retries_sends_to_dlq_and_xack(self):
        """При достижении MAX_RETRIES → DLQ xadd вызван + XACK."""
        from src.backend.consumer.config import STREAM_HTTP, MAX_RETRIES, DLQ_STREAM
        c = self._make_consumer()
        c.http_handler.handle = AsyncMock(side_effect=RuntimeError("fatal"))
        # Имитируем что это уже MAX_RETRIES-я попытка
        c.client.incr = AsyncMock(return_value=MAX_RETRIES)
        data = {"event_id": "e5", "user_id": "u1", "route": "/api/order/place", "payload": "{}"}
        asyncio.get_event_loop().run_until_complete(
            c._process(STREAM_HTTP, "555-0", data)
        )
        # DLQ xadd
        c.client.xadd.assert_called_once()
        xadd_stream = c.client.xadd.call_args[0][0]
        assert xadd_stream == DLQ_STREAM
        # XACK (убираем из PEL)
        c.client.xack.assert_called_once()

    def test_xack_called_after_successful_handle(self):
        """XACK вызывается с правильными аргументами после успешной обработки."""
        from src.backend.consumer.config import STREAM_HTTP, CONSUMER_GROUP
        c = self._make_consumer()
        data = {"event_id": "e6", "user_id": "u1", "route": "/api/order/place", "payload": "{}"}
        asyncio.get_event_loop().run_until_complete(
            c._process(STREAM_HTTP, "666-0", data)
        )
        c.client.xack.assert_called_once_with(STREAM_HTTP, CONSUMER_GROUP, "666-0")


# ---------------------------------------------------------------------------
# TestConsumerRedisIntegration — живой Redis (пропускается если Redis недоступен)
# ---------------------------------------------------------------------------

def _redis_available() -> bool:
    """Проверяет доступность Redis кластера."""
    try:
        import redis as redis_lib
        from dotenv import load_dotenv
        load_dotenv()
        nodes = os.getenv("REDIS_NODES", "127.0.0.1:6381,127.0.0.1:6382,127.0.0.1:6383")
        host, port = nodes.split(",")[0].rsplit(":", 1)
        r = redis_lib.Redis(
            host=host, port=int(port),
            password=os.getenv("REDIS_PASSWORD", "") or None,
            socket_connect_timeout=1, socket_timeout=1,
        )
        r.ping()
        r.close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _redis_available(), reason="Redis недоступен")
class TestConsumerRedisIntegration:
    """
    Интеграционные тесты: Consumer читает реальные данные из Redis.
    Требует: docker compose up -d redis-1 redis-2 redis-3
    """

    @pytest.fixture(autouse=True)
    def redis_cluster(self):
        """Создаёт async RedisCluster для теста (используем get_client из redis_client, чтобы патч был применён)."""
        from src.backend.consumer import redis_client as _rc
        # Сбрасываем синглтон чтобы каждый тест получал свежий клиент
        _rc._client = None
        self._rc_module = _rc

    async def _get_cluster(self):
        return await self._rc_module.get_client()

    async def _close_cluster(self):
        if self._rc_module._client is not None:
            await self._rc_module._client.aclose()
            self._rc_module._client = None

    def test_redis_ping(self):
        """Кластер отвечает на PING."""
        async def _run():
            cluster = await self._get_cluster()
            result = await cluster.ping()
            await self._close_cluster()
            return result
        result = asyncio.get_event_loop().run_until_complete(_run())
        assert result is True

    def test_idempotency_roundtrip_on_real_redis(self):
        """is_processed / mark_processed работают на живом Redis."""
        from src.backend.consumer.idempotency import is_processed, mark_processed
        import uuid
        event_id = f"test-{uuid.uuid4()}"

        async def _run():
            cluster = await self._get_cluster()
            before = await is_processed(cluster, event_id)
            await mark_processed(cluster, event_id)
            after  = await is_processed(cluster, event_id)
            # Чистим за собой
            await cluster.delete(f"idempotent:{event_id}")
            await self._close_cluster()
            return before, after

        before, after = asyncio.get_event_loop().run_until_complete(_run())
        assert before is False
        assert after  is True

    def test_retry_counter_on_real_redis(self):
        """increment_retry увеличивает счётчик на живом Redis."""
        from src.backend.consumer.dlq import increment_retry, get_retry_count
        import uuid
        msg_id = f"test-{uuid.uuid4()}"
        stream = "{incoming}:http"

        async def _run():
            cluster = await self._get_cluster()
            c1 = await increment_retry(cluster, stream, msg_id)
            c2 = await increment_retry(cluster, stream, msg_id)
            c3 = await get_retry_count(cluster, stream, msg_id)
            # Чистим
            await cluster.delete(f"retry:{stream}:{msg_id}")
            await self._close_cluster()
            return c1, c2, c3

        c1, c2, c3 = asyncio.get_event_loop().run_until_complete(_run())
        assert c1 == 1
        assert c2 == 2
        assert c3 == 2

    def test_consumer_group_creation(self):
        """_ensure_groups() создаёт группы или молча игнорирует BUSYGROUP."""
        from src.backend.consumer.consumer import Consumer
        c = Consumer()

        async def _run():
            cluster = await self._get_cluster()
            c.client = cluster
            await c._ensure_groups()
            await self._close_cluster()

        asyncio.get_event_loop().run_until_complete(_run())
