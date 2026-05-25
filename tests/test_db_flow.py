"""
End-to-end тесты: бизнес-код → Consumer → БД → GET эндпоинт.

Проверяем полный цикл:
  1. on_order/on_fill/on_close из бизнес-кода → сохраняется в SQLite
  2. GET /api/orders?token=... → возвращает сохранённые данные

БД: in-memory SQLite (в каждом тесте чистая БД через tmp_path).
Redis / MEXC не нужны.

Запуск:
    $env:PYTHONPATH = "."; py -m pytest tests/test_db_flow.py -v
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, os.path.abspath("."))


# ---------------------------------------------------------------------------
# Фикстура: изолированная БД через tmp_path
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    """Каждый тест работает со своим чистым файлом БД."""
    db_file = str(tmp_path / "test_trading.db")
    monkeypatch.setenv("DB_PATH", db_file)

    # Патчим DB_PATH прямо в модулях — они уже импортированы
    import src.backend.db.database as db_mod
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)

    loop = asyncio.get_event_loop()
    loop.run_until_complete(db_mod.init_db())
    yield db_file


# ---------------------------------------------------------------------------
# TestRepository — прямое сохранение и чтение
# ---------------------------------------------------------------------------

class TestRepository:
    """Проверяем save_* / get_* без Consumer и Trader."""

    def test_save_and_get_order(self):
        from src.backend.db.repository import save_order, get_orders
        loop = asyncio.get_event_loop()

        loop.run_until_complete(save_order(
            user_id="u1",
            wallet_name="MASTER",
            order_id="oid1",
            symbol="BTC_USDT",
            side=1,
            order_type=2,
            vol=10.0,
            deal_vol=0.0,
            price=None,
            state=1,
            event_type="NEW",
        ))

        orders = loop.run_until_complete(get_orders("u1"))
        assert len(orders) == 1
        assert orders[0]["order_id"] == "oid1"
        assert orders[0]["symbol"]   == "BTC_USDT"
        assert orders[0]["user_id"]  == "u1"

    def test_save_and_get_fill(self):
        from src.backend.db.repository import save_fill, get_fills
        loop = asyncio.get_event_loop()

        loop.run_until_complete(save_fill(
            user_id="u1",
            wallet_name="S1",
            symbol="ETH_USDT",
            side=1,
            qty=5.0,
            price=3000.0,
            fee=0.5,
            fill_id="f1",
            ts_ms=int(time.time() * 1000),
        ))

        fills = loop.run_until_complete(get_fills("u1"))
        assert len(fills) == 1
        assert fills[0]["symbol"] == "ETH_USDT"
        assert fills[0]["qty"]    == 5.0
        assert fills[0]["price"]  == 3000.0

    def test_save_and_get_position(self):
        from src.backend.db.repository import save_position, get_positions
        loop = asyncio.get_event_loop()

        loop.run_until_complete(save_position(
            user_id="u1",
            wallet_name="MASTER",
            symbol="BTC_USDT",
            direction="LONG",
            qty_closed=10.0,
            entry_avg=50000.0,
            exit_avg=51000.0,
            realized_pnl=10000.0,
            fees=50.0,
            roi=0.02,
        ))

        positions = loop.run_until_complete(get_positions("u1"))
        assert len(positions) == 1
        assert positions[0]["realized_pnl"] == 10000.0
        assert positions[0]["direction"]    == "LONG"

    def test_data_isolated_by_user_id(self):
        """get_orders для u2 не возвращает данные u1."""
        from src.backend.db.repository import save_order, get_orders
        loop = asyncio.get_event_loop()

        loop.run_until_complete(save_order(
            user_id="u1", wallet_name="MASTER", order_id="oid1",
            symbol="BTC_USDT", side=1, order_type=2,
            vol=1.0, deal_vol=0.0, price=None, state=1, event_type="NEW",
        ))

        orders_u2 = loop.run_until_complete(get_orders("u2"))
        assert len(orders_u2) == 0

    def test_multiple_orders_sorted_newest_first(self):
        """Ордера возвращаются от новых к старым."""
        from src.backend.db.repository import save_order, get_orders
        loop = asyncio.get_event_loop()

        for oid in ["oid_a", "oid_b", "oid_c"]:
            loop.run_until_complete(save_order(
                user_id="u1", wallet_name="MASTER", order_id=oid,
                symbol="BTC_USDT", side=1, order_type=2,
                vol=1.0, deal_vol=0.0, price=None, state=1, event_type="NEW",
            ))

        orders = loop.run_until_complete(get_orders("u1"))
        assert len(orders) == 3
        # DESC по ts → последний вставленный первый
        assert orders[0]["order_id"] == "oid_c"


# ---------------------------------------------------------------------------
# TestTraderRegistryWithDb — Trader коллбеки → БД
# ---------------------------------------------------------------------------

class TestTraderRegistryWithDb:
    """
    Проверяем что on_order / on_fill / on_close из Trader
    реально пишут в БД через TraderRegistry.
    """

    def _make_model_objects(self):
        from src.business.trading.models import (
            Wallet, OrderSnapshot, OrderEvent, Fill, PositionClosed
        )
        wallet = Wallet(name="MASTER", token="WEB_TOKEN")
        snap = OrderSnapshot(
            order_id="oid99", symbol="BTC_USDT", side=1, order_type=2,
            vol=10.0, deal_vol=5.0, price=50000.0, state=1,
        )
        order_ev = OrderEvent(type="NEW", wallet=wallet, snapshot=snap)
        fill = Fill(
            wallet=wallet, symbol="BTC_USDT", side=1,
            qty=5.0, price=50000.0, fee=0.5, fill_id="f99",
            ts_ms=int(time.time() * 1000),
        )
        pos = PositionClosed(
            type="POSITION_CLOSED", wallet=wallet, symbol="BTC_USDT",
            direction="LONG", qty_closed=10.0, entry_avg=50000.0,
            exit_avg=51000.0, realized_pnl=10000.0, fees=50.0, roi=0.02,
        )
        return order_ev, fill, pos

    @patch("src.business.trading.trader.MexcWsListener")
    @patch("src.business.trading.trader.MexcRest")
    def test_on_order_saves_to_db(self, mock_rest_cls, mock_ws_cls):
        from src.backend.consumer.trader_registry import TraderRegistry
        from src.business.trading.models import Wallet
        from src.backend.db.repository import get_orders

        mock_ws = MagicMock()
        mock_ws.open = AsyncMock()
        mock_ws.run  = AsyncMock()
        mock_ws_cls.return_value = mock_ws

        mock_rest = MagicMock()
        mock_rest.warmup = AsyncMock()
        mock_rest_cls.return_value = mock_rest

        registry = TraderRegistry()
        master   = Wallet(name="MASTER", token="WEB_MASTER")

        order_ev, fill, pos = self._make_model_objects()

        async def _run():
            t = await registry.start("u_db", master, [])
            # Имитируем EventBus.emit("order", ...) напрямую
            for cb in t.bus._subs.get("order", []):
                if asyncio.iscoroutinefunction(cb):
                    await cb(order_ev)
                else:
                    cb(order_ev)
            # Даём asyncio.create_task() шанс выполниться
            await asyncio.sleep(0.05)
            return await get_orders("u_db")

        orders = asyncio.get_event_loop().run_until_complete(_run())
        assert len(orders) >= 1
        assert orders[0]["order_id"] == "oid99"
        assert orders[0]["symbol"]   == "BTC_USDT"

    @patch("src.business.trading.trader.MexcWsListener")
    @patch("src.business.trading.trader.MexcRest")
    def test_on_fill_saves_to_db(self, mock_rest_cls, mock_ws_cls):
        from src.backend.consumer.trader_registry import TraderRegistry
        from src.business.trading.models import Wallet
        from src.backend.db.repository import get_fills

        mock_ws = MagicMock()
        mock_ws.open = AsyncMock()
        mock_ws.run  = AsyncMock()
        mock_ws_cls.return_value = mock_ws
        mock_rest = MagicMock()
        mock_rest.warmup = AsyncMock()
        mock_rest_cls.return_value = mock_rest

        registry = TraderRegistry()
        master   = Wallet(name="MASTER", token="WEB_MASTER")
        _, fill, _ = self._make_model_objects()

        async def _run():
            t = await registry.start("u_fill", master, [])
            for cb in t.bus._subs.get("fill", []):
                if asyncio.iscoroutinefunction(cb):
                    await cb(fill)
                else:
                    cb(fill)
            await asyncio.sleep(0.05)
            return await get_fills("u_fill")

        fills = asyncio.get_event_loop().run_until_complete(_run())
        assert len(fills) >= 1
        assert fills[0]["fill_id"] == "f99"
        assert fills[0]["qty"]     == 5.0

    @patch("src.business.trading.trader.MexcWsListener")
    @patch("src.business.trading.trader.MexcRest")
    def test_on_close_saves_to_db(self, mock_rest_cls, mock_ws_cls):
        from src.backend.consumer.trader_registry import TraderRegistry
        from src.business.trading.models import Wallet
        from src.backend.db.repository import get_positions

        mock_ws = MagicMock()
        mock_ws.open = AsyncMock()
        mock_ws.run  = AsyncMock()
        mock_ws_cls.return_value = mock_ws
        mock_rest = MagicMock()
        mock_rest.warmup = AsyncMock()
        mock_rest_cls.return_value = mock_rest

        registry = TraderRegistry()
        master   = Wallet(name="MASTER", token="WEB_MASTER")
        _, _, pos = self._make_model_objects()

        async def _run():
            t = await registry.start("u_pos", master, [])
            for cb in t.bus._subs.get("close", []):
                if asyncio.iscoroutinefunction(cb):
                    await cb(pos)
                else:
                    cb(pos)
            await asyncio.sleep(0.05)
            return await get_positions("u_pos")

        positions = asyncio.get_event_loop().run_until_complete(_run())
        assert len(positions) >= 1
        assert positions[0]["realized_pnl"] == 10000.0
        assert positions[0]["direction"]    == "LONG"


# ---------------------------------------------------------------------------
# TestTradingEndpoints — GET /api/orders, /api/fills, /api/positions
# ---------------------------------------------------------------------------

class TestTradingEndpoints:
    """
    Проверяем FastAPI эндпоинты через TestClient.
    БД уже инициализирована фикстурой isolated_db.
    """

    @pytest.fixture(autouse=True)
    def client(self):
        from fastapi.testclient import TestClient
        from src.backend.ingress.app.main import create_app
        app = create_app()
        self._client = TestClient(app, raise_server_exceptions=True)

    def _token(self, user_id: str = "u_api") -> str:
        resp = self._client.post("/auth/login", json={"user_id": user_id, "password": "pass123"})
        assert resp.status_code == 200
        return resp.json()["token"]

    def test_orders_empty(self):
        """GET /api/orders для нового пользователя → пустой список."""
        token = self._token()
        resp = self._client.get("/api/orders", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200
        assert resp.json() == []

    def test_orders_returns_saved_data(self):
        """Сохраняем ордер, затем GET /api/orders возвращает его."""
        from src.backend.db.repository import save_order
        token = self._token("u_order_api")
        asyncio.get_event_loop().run_until_complete(save_order(
            user_id="u_order_api", wallet_name="MASTER", order_id="oid_api",
            symbol="BTC_USDT", side=1, order_type=2,
            vol=10.0, deal_vol=0.0, price=50000.0, state=1, event_type="NEW",
        ))
        resp = self._client.get("/api/orders", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        assert data[0]["order_id"] == "oid_api"
        assert data[0]["symbol"]   == "BTC_USDT"

    def test_fills_returns_saved_data(self):
        """Сохраняем fill, затем GET /api/fills возвращает его."""
        from src.backend.db.repository import save_fill
        token = self._token("u_fill_api")
        asyncio.get_event_loop().run_until_complete(save_fill(
            user_id="u_fill_api", wallet_name="MASTER", symbol="ETH_USDT",
            side=1, qty=3.0, price=3000.0, fee=0.3, fill_id="fill_api",
            ts_ms=int(time.time() * 1000),
        ))
        resp = self._client.get("/api/fills", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        assert data[0]["fill_id"] == "fill_api"

    def test_positions_returns_saved_data(self):
        """Сохраняем позицию, затем GET /api/positions возвращает её."""
        from src.backend.db.repository import save_position
        token = self._token("u_pos_api")
        asyncio.get_event_loop().run_until_complete(save_position(
            user_id="u_pos_api", wallet_name="MASTER", symbol="BTC_USDT",
            direction="SHORT", qty_closed=5.0, entry_avg=60000.0,
            exit_avg=58000.0, realized_pnl=10000.0, fees=50.0, roi=0.033,
        ))
        resp = self._client.get("/api/positions", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        assert data[0]["direction"]    == "SHORT"
        assert data[0]["realized_pnl"] == 10000.0

    def test_orders_invalid_token(self):
        """Невалидный токен → 401."""
        resp = self._client.get("/api/orders", headers={"Authorization": "Bearer invalid.token.here"})
        assert resp.status_code == 401

    def test_orders_missing_token(self):
        """Отсутствующий Authorization → 401."""
        resp = self._client.get("/api/orders")
        assert resp.status_code == 401
