from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

from src.business.trading.copier import Copier
from src.business.trading.models import OrderEvent, OrderSnapshot, Wallet
from src.business.trading.pnl_ledger import PnLLedger
from src.business.trading.trader import Trader
from src.backend.consumer.handlers.query_handler import _to_wallet_cfg


def test_pnl_ledger_reversal_keeps_open_remainder_position():
    ledger = PnLLedger()

    # Открыли short 2 контракта.
    closed = ledger.process_fill(symbol="BTC_USDT", side=3, qty=2.0, price=100.0, fee=0.0)
    assert closed is None

    # Buy 3 контракта: закрыли short 2 и открыли long 1.
    closed = ledger.process_fill(symbol="BTC_USDT", side=1, qty=3.0, price=90.0, fee=0.0)

    assert closed is not None
    assert closed["direction"] == "SHORT"
    assert closed["qty_closed"] == 2.0
    assert closed["entry_avg"] == 100.0
    assert closed["exit_avg"] == 90.0
    assert closed["realized_pnl"] == 20.0

    # После разворота должна остаться открытая long-позиция 1 контракт по 90.
    long_pos = ledger.positions[("BTC_USDT", "LONG")]
    short_pos = ledger.positions[("BTC_USDT", "SHORT")]
    assert long_pos.qty == 1.0
    assert long_pos.avg_entry == 90.0
    assert short_pos.qty == 0.0


def test_copier_sync_tpsl_applies_runtime_values_for_custom_slave():
    class DummyRest:
        async def change_tpsl(self, token, order_id, sl, tp, proxy):
            return {"success": True}

    rest = DummyRest()
    rest.change_tpsl = AsyncMock(return_value={"success": True})

    slave_copy = Wallet(name="S_COPY", token="copy-token", copy_tp_sl_from_master=True)
    slave_custom = Wallet(name="S_CUSTOM", token="custom-token", tp_percent=5.0, sl_percent=2.5)

    copier = Copier(rest, [slave_copy, slave_custom])
    master_oid = "m-1"

    copier.links[master_oid] = {
        "S_COPY": "1001",
        "S_CUSTOM": "1002",
    }
    copier._slave_meta[master_oid] = {
        "S_COPY": {"copy_tp_sl_from_master": True},
        "S_CUSTOM": {"copy_tp_sl_from_master": False},
    }

    asyncio.get_event_loop().run_until_complete(copier._sync_tpsl(master_oid, sl=0.0, tp=101.5))

    # Явные runtime-уровни мастера применяем и в custom-режиме.
    assert rest.change_tpsl.await_count == 2
    args_by_token = {call.args[0]: call.args for call in rest.change_tpsl.await_args_list}

    copy_args = args_by_token["copy-token"]
    custom_args = args_by_token["custom-token"]

    assert copy_args[1] == "1001"
    assert custom_args[1] == "1002"
    assert copy_args[2] is None  # stopLossPrice=0 нормализуется в None
    assert custom_args[2] is None
    assert copy_args[3] == 101.5
    assert custom_args[3] == 101.5


def test_copier_sync_tpsl_custom_mode_skips_empty_runtime_values():
    class DummyRest:
        async def change_tpsl(self, token, order_id, sl, tp, proxy):
            return {"success": True}

    rest = DummyRest()
    rest.change_tpsl = AsyncMock(return_value={"success": True})

    slave_custom = Wallet(name="S_CUSTOM", token="custom-token", tp_percent=5.0, sl_percent=2.5)
    copier = Copier(rest, [slave_custom])
    master_oid = "m-2"

    copier.links[master_oid] = {
        "S_CUSTOM": "2002",
    }
    copier._slave_meta[master_oid] = {
        "S_CUSTOM": {"copy_tp_sl_from_master": False},
    }

    asyncio.get_event_loop().run_until_complete(copier._sync_tpsl(master_oid, sl=0.0, tp=0.0))

    # Пустой runtime апдейт (оба None после нормализации) custom-режим не перетирает.
    assert rest.change_tpsl.await_count == 0


def test_trader_uses_slave_effective_side_for_pnl_fetch():
    master = Wallet(name="MASTER", token="master-token")
    slave = Wallet(name="S1", token="slave-token")
    trader = Trader(master, [slave])

    master_oid = "master-order-1"
    trader.copier.links[master_oid] = {"S1": "slave-order-1"}
    trader.copier._slave_meta[master_oid] = {"S1": {"side": 2}}

    calls = []

    async def fake_fetch(wallet, order_id, side):
        calls.append((wallet.name, order_id, side))

    trader._fetch_and_apply_deals = fake_fetch  # type: ignore[assignment]

    ev = OrderEvent(
        type="UPDATE",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id=master_oid,
            symbol="BTC_USDT",
            side=1,
            order_type=2,
            vol=1.0,
            deal_vol=1.0,
        ),
        changes={"dealVol": (0.0, 1.0)},
    )

    loop = asyncio.get_event_loop()
    loop.run_until_complete(trader._pnl_from_order_event(ev))

    poll_task = trader._slave_poll_tasks.get(master_oid)
    if poll_task:
        poll_task.cancel()
        loop.run_until_complete(asyncio.gather(poll_task, return_exceptions=True))

    slave_calls = [c for c in calls if c[0] == "S1"]
    assert slave_calls
    assert slave_calls[0][2] == 2


def test_trader_close_all_positions_closes_master_and_slaves():
    master = Wallet(name="MASTER", token="master-token")
    slave = Wallet(name="S1", token="slave-token")
    trader = Trader(master, [slave])

    async def fake_get_open_positions(token, symbol=None, proxy=None):
        if token == "master-token":
            return {
                "success": True,
                "data": [
                    {
                        "symbol": "BTC_USDT",
                        "positionType": 1,
                        "holdVol": 3,
                    }
                ],
            }
        return {
            "success": True,
            "data": [
                {
                    "symbol": "BTC_USDT",
                    "positionType": 2,
                    "holdVol": 5,
                }
            ],
        }

    trader.rest.get_open_positions = AsyncMock(side_effect=fake_get_open_positions)  # type: ignore[assignment]
    trader.rest.place_market = AsyncMock(return_value={"success": True, "data": {"orderId": "x"}})  # type: ignore[assignment]

    result = asyncio.get_event_loop().run_until_complete(trader.close_all_positions())

    assert result["ok"] is True
    assert result["attempted"] == 2
    assert result["closed"] == 2
    assert trader.rest.place_market.await_count == 2

    calls_by_token = {call.kwargs["token"]: call.kwargs for call in trader.rest.place_market.await_args_list}
    assert calls_by_token["master-token"]["side_code"] == 4
    assert calls_by_token["master-token"]["vol"] == 3
    assert calls_by_token["slave-token"]["side_code"] == 2
    assert calls_by_token["slave-token"]["vol"] == 5


def test_trader_close_all_positions_price_error_retries_market_type5():
    master = Wallet(name="MASTER", token="master-token")
    trader = Trader(master, [])

    trader.rest.get_open_positions = AsyncMock(return_value={  # type: ignore[assignment]
        "success": True,
        "data": [{"symbol": "BTC_USDT", "positionType": 1, "holdVol": 2}],
    })
    trader.rest.place_market = AsyncMock(  # type: ignore[assignment]
        side_effect=[
            {"success": False, "code": 2007, "message": "Order price error"},
            {"success": True, "data": {"orderId": "retry-ok"}},
        ]
    )

    result = asyncio.get_event_loop().run_until_complete(trader.close_all_positions())

    assert result["ok"] is True
    assert result["attempted"] == 1
    assert result["closed"] == 1
    assert trader.rest.place_market.await_count == 2
    first_call = trader.rest.place_market.await_args_list[0].kwargs
    second_call = trader.rest.place_market.await_args_list[1].kwargs
    assert first_call["market_type"] == 2
    assert second_call["market_type"] == 5


def test_trader_close_all_positions_humanizes_invalid_token_error():
    master = Wallet(name="MASTER", token="bad-token")
    trader = Trader(master, [])

    trader.rest.get_open_positions = AsyncMock(  # type: ignore[assignment]
        side_effect=UnicodeEncodeError(
            "latin-1",
            "а",
            0,
            1,
            "ordinal not in range(256)",
        )
    )

    result = asyncio.get_event_loop().run_until_complete(trader.close_all_positions())

    assert result["ok"] is False
    assert result["attempted"] == 0
    assert result["closed"] == 0
    errors = result["wallets"][0]["errors"]
    assert errors
    assert "invalid token encoding" in errors[0]


def test_copier_price_error_limit_fallbacks_to_market_type2():
    class DummyRest:
        pass

    rest = DummyRest()
    rest.place_limit_with_tpsl = AsyncMock(
        return_value={"success": False, "code": 2007, "message": "Order price error"}
    )
    rest.place_market = AsyncMock(
        return_value={"success": True, "data": {"orderId": "slave-oid-1"}}
    )
    rest.set_leverage = AsyncMock(return_value={"success": True})
    rest.change_tpsl = AsyncMock(return_value={"success": True})
    rest.vol_for_usdt = AsyncMock(return_value=1)
    rest.cancel_orders_by_ids = AsyncMock(return_value={"success": True})

    slave = Wallet(name="S1", token="slave-token")
    copier = Copier(rest, [slave])
    master = Wallet(name="MASTER", token="master-token")

    ev = OrderEvent(
        type="NEW",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id="master-oid-1",
            symbol="BTC_USDT",
            side=1,
            order_type=1,
            vol=2.0,
            deal_vol=0.0,
            price=72770.4,
            state=3,
        ),
        changes={},
    )

    asyncio.get_event_loop().run_until_complete(copier.handle_order_event(ev))

    rest.place_limit_with_tpsl.assert_awaited_once()
    rest.place_market.assert_awaited_once()
    market_kwargs = rest.place_market.await_args.kwargs
    assert market_kwargs["market_type"] == 2
    assert copier.links["master-oid-1"]["S1"] == "slave-oid-1"


def test_copier_price_error_market_type2_fallbacks_to_type5():
    class DummyRest:
        pass

    rest = DummyRest()
    rest.place_limit_with_tpsl = AsyncMock(return_value={"success": True, "data": {}})
    rest.place_market = AsyncMock(
        side_effect=[
            {"success": False, "code": 2007, "message": "Order price error"},
            {"success": True, "data": {"orderId": "slave-oid-2"}},
        ]
    )
    rest.set_leverage = AsyncMock(return_value={"success": True})
    rest.change_tpsl = AsyncMock(return_value={"success": True})
    rest.vol_for_usdt = AsyncMock(return_value=1)
    rest.cancel_orders_by_ids = AsyncMock(return_value={"success": True})

    slave = Wallet(name="S1", token="slave-token")
    copier = Copier(rest, [slave])
    master = Wallet(name="MASTER", token="master-token")

    ev = OrderEvent(
        type="NEW",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id="master-oid-2",
            symbol="BTC_USDT",
            side=1,
            order_type=2,
            vol=2.0,
            deal_vol=0.0,
            price=72770.4,
            state=3,
        ),
        changes={},
    )

    asyncio.get_event_loop().run_until_complete(copier.handle_order_event(ev))

    assert rest.place_market.await_count == 2
    first_kwargs = rest.place_market.await_args_list[0].kwargs
    second_kwargs = rest.place_market.await_args_list[1].kwargs
    assert first_kwargs["market_type"] == 2
    assert second_kwargs["market_type"] == 5
    assert copier.links["master-oid-2"]["S1"] == "slave-oid-2"


def test_copier_leverage_error_retries_with_order_leverage_payload():
    class DummyRest:
        pass

    rest = DummyRest()
    rest.place_limit_with_tpsl = AsyncMock(return_value={"success": True, "data": {}})
    rest.place_market = AsyncMock(
        side_effect=[
            {"success": False, "code": 2007, "message": "Order price error"},
            {
                "success": False,
                "code": 2006,
                "message": "Leverage multiplier must be within the upper limit 500 and lower limit 1",
                "_extend": {"min": 1, "max": 500},
            },
            {"success": True, "data": {"orderId": "slave-oid-3"}},
        ]
    )
    rest.set_leverage = AsyncMock(return_value={"success": True})
    rest.change_tpsl = AsyncMock(return_value={"success": True})
    rest.vol_for_usdt = AsyncMock(return_value=1)
    rest.cancel_orders_by_ids = AsyncMock(return_value={"success": True})

    slave = Wallet(name="S1", token="slave-token")
    copier = Copier(rest, [slave])
    master = Wallet(name="MASTER", token="master-token")

    ev = OrderEvent(
        type="NEW",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id="master-oid-3",
            symbol="BTC_USDT",
            side=1,
            order_type=2,
            vol=2.0,
            deal_vol=0.0,
            price=72770.4,
            state=3,
        ),
        changes={},
    )

    asyncio.get_event_loop().run_until_complete(copier.handle_order_event(ev))

    assert rest.set_leverage.await_count == 0
    assert rest.place_market.await_count == 3
    third_kwargs = rest.place_market.await_args_list[2].kwargs
    assert third_kwargs["leverage"] == 20
    assert copier.links["master-oid-3"]["S1"] == "slave-oid-3"


def test_copier_copy_mode_uses_master_open_position_leverage():
    class DummyRest:
        pass

    rest = DummyRest()
    rest.place_limit_with_tpsl = AsyncMock(return_value={"success": True, "data": {}})
    rest.place_market = AsyncMock(return_value={"success": True, "data": {"orderId": "slave-oid-copy-lev"}})
    rest.get_open_positions = AsyncMock(
        return_value={
            "success": True,
            "data": [
                {
                    "symbol": "BTC_USDT",
                    "positionType": 1,
                    "holdVol": 3,
                    "leverage": 77,
                }
            ],
        }
    )
    rest.set_leverage = AsyncMock(return_value={"success": True})
    rest.change_tpsl = AsyncMock(return_value={"success": True})
    rest.vol_for_usdt = AsyncMock(return_value=1)
    rest.cancel_orders_by_ids = AsyncMock(return_value={"success": True})

    slave = Wallet(name="S1", token="slave-token", mode="copy")
    copier = Copier(rest, [slave])
    master = Wallet(name="MASTER", token="master-token")

    ev = OrderEvent(
        type="NEW",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id="master-oid-copy-lev",
            symbol="BTC_USDT",
            side=1,
            order_type=5,
            vol=3.0,
            deal_vol=3.0,
            price=72770.4,
            state=3,
        ),
        changes={},
    )

    asyncio.get_event_loop().run_until_complete(copier.handle_order_event(ev))

    rest.get_open_positions.assert_awaited_once()
    rest.place_market.assert_awaited_once()
    kwargs = rest.place_market.await_args.kwargs
    assert kwargs["leverage"] == 77
    assert copier.links["master-oid-copy-lev"]["S1"] == "slave-oid-copy-lev"


def test_copier_copy_mode_leverage_retry_keeps_master_leverage_not_default_20():
    class DummyRest:
        pass

    rest = DummyRest()
    rest.place_limit_with_tpsl = AsyncMock(return_value={"success": True, "data": {}})
    rest.place_market = AsyncMock(
        side_effect=[
            {
                "success": False,
                "code": 2006,
                "message": "Leverage multiplier must be within the upper limit 500 and lower limit 1",
                "_extend": {"min": 1, "max": 500},
            },
            {"success": True, "data": {"orderId": "slave-oid-copy-lv-retry"}},
        ]
    )
    rest.get_open_positions = AsyncMock(
        return_value={
            "success": True,
            "data": [
                {
                    "symbol": "BTC_USDT",
                    "positionType": 1,
                    "holdVol": 3,
                    "leverage": 55,
                }
            ],
        }
    )
    rest.set_leverage = AsyncMock(return_value={"success": True})
    rest.change_tpsl = AsyncMock(return_value={"success": True})
    rest.vol_for_usdt = AsyncMock(return_value=1)
    rest.cancel_orders_by_ids = AsyncMock(return_value={"success": True})

    slave = Wallet(name="S1", token="slave-token", mode="copy")
    copier = Copier(rest, [slave])
    master = Wallet(name="MASTER", token="master-token")

    ev = OrderEvent(
        type="NEW",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id="master-oid-copy-lv-retry",
            symbol="BTC_USDT",
            side=1,
            order_type=5,
            vol=3.0,
            deal_vol=3.0,
            price=72770.4,
            state=3,
        ),
        changes={},
    )

    asyncio.get_event_loop().run_until_complete(copier.handle_order_event(ev))

    assert rest.place_market.await_count == 2
    first_kwargs = rest.place_market.await_args_list[0].kwargs
    second_kwargs = rest.place_market.await_args_list[1].kwargs
    assert first_kwargs["leverage"] == 55
    assert second_kwargs["leverage"] == 55
    assert second_kwargs["leverage"] != 20
    assert copier.links["master-oid-copy-lv-retry"]["S1"] == "slave-oid-copy-lv-retry"


def test_copier_skips_set_leverage_for_market_open_orders():
    class DummyRest:
        pass

    rest = DummyRest()
    rest.place_market = AsyncMock(
        side_effect=[
            {"success": True, "data": {"orderId": "slave-oid-a"}},
            {"success": True, "data": {"orderId": "slave-oid-b"}},
        ]
    )
    rest.place_limit_with_tpsl = AsyncMock(return_value={"success": True, "data": {}})
    rest.set_leverage = AsyncMock(return_value={"success": True})
    rest.change_tpsl = AsyncMock(return_value={"success": True})
    rest.vol_for_usdt = AsyncMock(return_value=1)
    rest.cancel_orders_by_ids = AsyncMock(return_value={"success": True})

    slave = Wallet(name="S1", token="slave-token", leverage=30)
    copier = Copier(rest, [slave])
    master = Wallet(name="MASTER", token="master-token")

    ev1 = OrderEvent(
        type="NEW",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id="master-oid-4",
            symbol="BTC_USDT",
            side=1,
            order_type=2,
            vol=2.0,
            deal_vol=0.0,
            price=72770.4,
            state=3,
        ),
        changes={},
    )
    ev2 = OrderEvent(
        type="NEW",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id="master-oid-5",
            symbol="BTC_USDT",
            side=1,
            order_type=2,
            vol=2.0,
            deal_vol=0.0,
            price=72770.4,
            state=3,
        ),
        changes={},
    )

    loop = asyncio.get_event_loop()
    loop.run_until_complete(copier.handle_order_event(ev1))
    loop.run_until_complete(copier.handle_order_event(ev2))

    assert rest.set_leverage.await_count == 0
    assert copier.links["master-oid-4"]["S1"] == "slave-oid-a"
    assert copier.links["master-oid-5"]["S1"] == "slave-oid-b"


def test_copier_does_not_set_leverage_for_close_side():
    class DummyRest:
        pass

    rest = DummyRest()
    rest.place_limit_with_tpsl = AsyncMock(return_value={"success": True, "data": {}})
    rest.place_market = AsyncMock(return_value={"success": True, "data": {"orderId": "slave-oid-close"}})
    rest.set_leverage = AsyncMock(return_value={"success": True})
    rest.change_tpsl = AsyncMock(return_value={"success": True})
    rest.vol_for_usdt = AsyncMock(return_value=1)
    rest.cancel_orders_by_ids = AsyncMock(return_value={"success": True})

    slave = Wallet(name="S1", token="slave-token", leverage=30)
    copier = Copier(rest, [slave])
    master = Wallet(name="MASTER", token="master-token")

    ev = OrderEvent(
        type="NEW",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id="master-oid-6",
            symbol="BTC_USDT",
            side=4,
            order_type=2,
            vol=2.0,
            deal_vol=2.0,
            price=72770.4,
            state=3,
        ),
        changes={},
    )

    asyncio.get_event_loop().run_until_complete(copier.handle_order_event(ev))

    assert rest.set_leverage.await_count == 0
    assert copier.links["master-oid-6"]["S1"] == "slave-oid-close"


def test_copier_calc_tpsl_leverage_aware_target_percent():
    class DummyRest:
        pass

    copier = Copier(DummyRest(), [])

    # 2% target при 40x -> 0.05% движения цены.
    sl, tp = copier._calc_tpsl(
        side=1,
        entry_price=100.0,
        sl_pct=2.0,
        tp_pct=2.0,
        leverage=40,
    )
    assert abs((tp or 0) - 100.05) < 1e-9
    assert abs((sl or 0) - 99.95) < 1e-9


def test_copier_calc_tpsl_without_leverage_keeps_price_percent():
    class DummyRest:
        pass

    copier = Copier(DummyRest(), [])

    sl, tp = copier._calc_tpsl(
        side=1,
        entry_price=100.0,
        sl_pct=2.0,
        tp_pct=2.0,
        leverage=None,
    )
    assert abs((tp or 0) - 102.0) < 1e-9
    assert abs((sl or 0) - 98.0) < 1e-9


def test_copier_market_custom_tpsl_uses_slave_entry_price():
    class DummyRest:
        pass

    rest = DummyRest()
    rest.place_limit_with_tpsl = AsyncMock(return_value={"success": True, "data": {}})
    rest.place_market = AsyncMock(return_value={"success": True, "data": {"orderId": "slave-oid-entry"}})
    rest.set_leverage = AsyncMock(return_value={"success": True})
    rest.change_tpsl = AsyncMock(return_value={"success": True})
    rest.vol_for_usdt = AsyncMock(return_value=1)
    rest.cancel_orders_by_ids = AsyncMock(return_value={"success": True})
    rest.get_order_status = AsyncMock(return_value={"success": True, "data": {"dealAvgPrice": 101.0}})
    rest.get_order_deals = AsyncMock(return_value={"success": True, "data": []})

    slave = Wallet(name="S1", token="slave-token", leverage=10, tp_percent=2.0, sl_percent=2.0)
    copier = Copier(rest, [slave])
    master = Wallet(name="MASTER", token="master-token")

    ev = OrderEvent(
        type="NEW",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id="master-oid-7",
            symbol="BTC_USDT",
            side=1,
            order_type=2,
            vol=2.0,
            deal_vol=2.0,
            price=100.0,
            state=3,
        ),
        changes={},
    )

    asyncio.get_event_loop().run_until_complete(copier.handle_order_event(ev))

    rest.change_tpsl.assert_awaited_once()
    args = rest.change_tpsl.await_args[0]
    # При 10x и цели 2% -> move 0.2% от фактической цены входа 101.0
    assert abs(float(args[2]) - 100.798) < 1e-6
    assert abs(float(args[3]) - 101.202) < 1e-6


def test_to_wallet_cfg_copy_mode_clears_params_leverage():
    row = {
        "uid": "S1",
        "token": "slave-token",
        "proxy": "",
    }
    settings = {
        "current": {
            "mode": "copy",
            "leverage": "40",
            "amount": "123",
            "delay": "15",
            "tpsl": "2",
        },
        "defaults": {
            "mode": "params_current",
            "leverage": "25",
            "amount": "10",
            "delay": "5",
            "tpsl": "5",
        },
    }

    cfg = _to_wallet_cfg(row, settings)

    assert cfg["leverage"] is None
    assert cfg["entry_amount_usdt"] is None
    assert cfg["delay_sec"] == 0.0
    assert cfg["tp_percent"] is None
    assert cfg["sl_percent"] is None
    assert cfg["copy_tp_sl_from_master"] is True


def test_to_wallet_cfg_copy_mode_supports_delay_range_when_enabled():
    row = {
        "uid": "S1",
        "token": "slave-token",
        "proxy": "",
    }
    settings = {
        "current": {
            "mode": "copy",
            "delay_enabled": "1",
            "delay_min": "1",
            "delay_max": "2",
        },
        "defaults": {},
    }

    cfg = _to_wallet_cfg(row, settings)

    assert cfg["mode"] == "copy"
    assert cfg["delay_enabled"] is True
    assert abs(cfg["delay_min_sec"] - 1.0) < 1e-9
    assert abs(cfg["delay_max_sec"] - 2.0) < 1e-9
    # delay_sec хранит верхнюю границу для backward-compatible таймаутов/polling.
    assert abs(cfg["delay_sec"] - 2.0) < 1e-9


def test_copier_insufficient_does_not_do_extra_same_side_retry():
    class DummyRest:
        pass

    rest = DummyRest()
    rest.place_limit_with_tpsl = AsyncMock(return_value={"success": True, "data": {}})
    rest.place_market = AsyncMock(
        side_effect=[
            {"success": False, "code": 2007, "message": "Order price error"},
            {
                "success": False,
                "code": 2006,
                "message": "Leverage multiplier must be within the upper limit 500 and lower limit 1",
                "_extend": {"min": 1, "max": 500},
            },
            {"success": False, "code": 2007, "message": "Order price error"},
            {"success": False, "code": 2005, "message": "Insufficient available balance"},
        ]
    )
    rest.set_leverage = AsyncMock(return_value={"success": True})
    rest.change_tpsl = AsyncMock(return_value={"success": True})
    rest.vol_for_usdt = AsyncMock(return_value=1)
    rest.cancel_orders_by_ids = AsyncMock(return_value={"success": True})

    slave = Wallet(name="S1", token="slave-token")
    copier = Copier(rest, [slave])
    master = Wallet(name="MASTER", token="master-token")

    ev = OrderEvent(
        type="NEW",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id="master-oid-8",
            symbol="BTC_USDT",
            side=1,
            order_type=2,
            vol=2.0,
            deal_vol=0.0,
            price=72770.4,
            state=3,
        ),
        changes={},
    )

    asyncio.get_event_loop().run_until_complete(copier.handle_order_event(ev))

    # 4 market calls: initial, type=5 fallback, leverage retry type=2, type=5 fallback.
    # No immediate same-side retry after insufficient.
    assert rest.place_market.await_count == 4
    assert "S1" not in copier.links.get("master-oid-8", {})


def test_copier_close_side_ignores_entry_amount_volume_calc():
    class DummyRest:
        pass

    rest = DummyRest()
    rest.place_limit_with_tpsl = AsyncMock(return_value={"success": True, "data": {}})
    rest.place_market = AsyncMock(return_value={"success": True, "data": {"orderId": "slave-oid-close-amt"}})
    rest.set_leverage = AsyncMock(return_value={"success": True})
    rest.change_tpsl = AsyncMock(return_value={"success": True})
    rest.vol_for_usdt = AsyncMock(return_value=99)
    rest.cancel_orders_by_ids = AsyncMock(return_value={"success": True})

    slave = Wallet(name="S1", token="slave-token", leverage=40, entry_amount_usdt=1.0)
    copier = Copier(rest, [slave])
    master = Wallet(name="MASTER", token="master-token")

    ev = OrderEvent(
        type="NEW",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id="master-oid-close-amt",
            symbol="BTC_USDT",
            side=4,
            order_type=5,
            vol=2.0,
            deal_vol=2.0,
            price=72770.4,
            state=3,
        ),
        changes={},
    )

    asyncio.get_event_loop().run_until_complete(copier.handle_order_event(ev))

    assert rest.vol_for_usdt.await_count == 0
    rest.place_market.assert_awaited_once()
    kwargs = rest.place_market.await_args.kwargs
    assert kwargs["vol"] == 2
    assert kwargs["leverage"] is None
    assert copier.links["master-oid-close-amt"]["S1"] == "slave-oid-close-amt"


def test_copier_open_6026_retries_without_leverage_then_master_volume():
    class DummyRest:
        pass

    rest = DummyRest()
    rest.place_limit_with_tpsl = AsyncMock(return_value={"success": True, "data": {}})
    rest.place_market = AsyncMock(
        side_effect=[
            {
                "success": False,
                "code": 6026,
                "message": "Position opening is unavailable until risk control verification is completed",
            },
            {
                "success": False,
                "code": 6026,
                "message": "Position opening is unavailable until risk control verification is completed",
            },
            {
                "success": False,
                "code": 6026,
                "message": "Position opening is unavailable until risk control verification is completed",
            },
            {"success": True, "data": {"orderId": "slave-oid-rc"}},
        ]
    )
    rest.set_leverage = AsyncMock(return_value={"success": True})
    rest.change_tpsl = AsyncMock(return_value={"success": True})
    rest.vol_for_usdt = AsyncMock(return_value=5)
    rest.cancel_orders_by_ids = AsyncMock(return_value={"success": True})

    slave = Wallet(name="S1", token="slave-token", leverage=40, entry_amount_usdt=1.0)
    copier = Copier(rest, [slave])
    master = Wallet(name="MASTER", token="master-token")

    ev = OrderEvent(
        type="NEW",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id="master-oid-6026",
            symbol="BTC_USDT",
            side=1,
            order_type=5,
            vol=4.0,
            deal_vol=0.0,
            price=72770.4,
            state=3,
        ),
        changes={},
    )

    asyncio.get_event_loop().run_until_complete(copier.handle_order_event(ev))

    assert rest.place_market.await_count == 4
    first_kwargs = rest.place_market.await_args_list[0].kwargs
    second_kwargs = rest.place_market.await_args_list[1].kwargs
    third_kwargs = rest.place_market.await_args_list[2].kwargs
    fourth_kwargs = rest.place_market.await_args_list[3].kwargs

    assert first_kwargs["vol"] == 5
    assert first_kwargs["leverage"] == 40
    assert second_kwargs["vol"] == 5
    assert second_kwargs["leverage"] is None
    assert third_kwargs["vol"] == 5
    assert third_kwargs["leverage"] == 1
    assert fourth_kwargs["vol"] == 4
    assert fourth_kwargs["leverage"] == 1
    assert copier.links["master-oid-6026"]["S1"] == "slave-oid-rc"


def test_copier_copy_open_6026_retries_without_leverage():
    class DummyRest:
        pass

    rest = DummyRest()
    rest.place_limit_with_tpsl = AsyncMock(return_value={"success": True, "data": {}})
    rest.place_market = AsyncMock(
        side_effect=[
            {
                "success": False,
                "code": 6026,
                "message": "Position opening is unavailable until risk control verification is completed",
            },
            {
                "success": False,
                "code": 6026,
                "message": "Position opening is unavailable until risk control verification is completed",
            },
            {"success": True, "data": {"orderId": "slave-oid-copy-rc"}},
        ]
    )
    rest.set_leverage = AsyncMock(return_value={"success": True})
    rest.change_tpsl = AsyncMock(return_value={"success": True})
    rest.vol_for_usdt = AsyncMock(return_value=1)
    rest.cancel_orders_by_ids = AsyncMock(return_value={"success": True})

    slave = Wallet(name="S1", token="slave-token", mode="copy", leverage=40)
    copier = Copier(rest, [slave])
    master = Wallet(name="MASTER", token="master-token")

    ev = OrderEvent(
        type="NEW",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id="master-oid-copy-6026",
            symbol="BTC_USDT",
            side=1,
            order_type=5,
            vol=3.0,
            deal_vol=0.0,
            price=72770.4,
            state=3,
        ),
        changes={},
    )

    asyncio.get_event_loop().run_until_complete(copier.handle_order_event(ev))

    assert rest.place_market.await_count == 3
    first_kwargs = rest.place_market.await_args_list[0].kwargs
    second_kwargs = rest.place_market.await_args_list[1].kwargs
    third_kwargs = rest.place_market.await_args_list[2].kwargs

    assert first_kwargs["leverage"] == 40
    assert first_kwargs["market_type"] == 2
    assert second_kwargs["leverage"] is None
    assert second_kwargs["market_type"] == 5
    assert third_kwargs["leverage"] == 1
    assert third_kwargs["market_type"] == 5
    assert copier.links["master-oid-copy-6026"]["S1"] == "slave-oid-copy-rc"


def test_copier_delay_range_applies_random_per_slave():
    class DummyRest:
        pass

    rest = DummyRest()
    rest.place_limit_with_tpsl = AsyncMock(return_value={"success": True, "data": {}})
    rest.place_market = AsyncMock(
        side_effect=[
            {"success": True, "data": {"orderId": "slave-oid-delay-1"}},
            {"success": True, "data": {"orderId": "slave-oid-delay-2"}},
        ]
    )
    rest.get_open_positions = AsyncMock(return_value={"success": True, "data": []})
    rest.set_leverage = AsyncMock(return_value={"success": True})
    rest.change_tpsl = AsyncMock(return_value={"success": True})
    rest.vol_for_usdt = AsyncMock(return_value=1)
    rest.cancel_orders_by_ids = AsyncMock(return_value={"success": True})

    slave_1 = Wallet(name="S1", token="slave-token-1", mode="copy", delay_enabled=True, delay_min_sec=1.0, delay_max_sec=2.0)
    slave_2 = Wallet(name="S2", token="slave-token-2", mode="copy", delay_enabled=True, delay_min_sec=1.0, delay_max_sec=2.0)
    copier = Copier(rest, [slave_1, slave_2])
    master = Wallet(name="MASTER", token="master-token")

    ev = OrderEvent(
        type="NEW",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id="master-oid-delay-range",
            symbol="BTC_USDT",
            side=1,
            order_type=5,
            vol=3.0,
            deal_vol=3.0,
            price=72770.4,
            state=3,
        ),
        changes={},
    )

    with patch("src.business.trading.copier.random.uniform", side_effect=[1.21, 1.67]), patch(
        "src.business.trading.copier.asyncio.sleep",
        new_callable=AsyncMock,
    ) as sleep_mock:
        asyncio.get_event_loop().run_until_complete(copier.handle_order_event(ev))

    assert sleep_mock.await_count == 2
    slept = [round(call.args[0], 2) for call in sleep_mock.await_args_list]
    assert slept == [1.21, 1.67]
    assert copier.links["master-oid-delay-range"]["S1"] == "slave-oid-delay-1"
    assert copier.links["master-oid-delay-range"]["S2"] == "slave-oid-delay-2"


def test_copier_copy_6026_attempts_set_leverage_one_before_last_retry():
    class DummyRest:
        pass

    rest = DummyRest()
    rest.place_limit_with_tpsl = AsyncMock(return_value={"success": True, "data": {}})
    rest.place_market = AsyncMock(
        side_effect=[
            {
                "success": False,
                "code": 6026,
                "message": "Position opening is unavailable until risk control verification is completed",
            },
            {
                "success": False,
                "code": 6026,
                "message": "Position opening is unavailable until risk control verification is completed",
            },
            {"success": True, "data": {"orderId": "slave-oid-copy-l1"}},
        ]
    )
    rest.set_leverage = AsyncMock(return_value={"success": True})
    rest.change_tpsl = AsyncMock(return_value={"success": True})
    rest.vol_for_usdt = AsyncMock(return_value=1)
    rest.cancel_orders_by_ids = AsyncMock(return_value={"success": True})

    slave = Wallet(name="S1", token="slave-token", mode="copy", leverage=40)
    copier = Copier(rest, [slave])
    master = Wallet(name="MASTER", token="master-token")

    ev = OrderEvent(
        type="NEW",
        wallet=master,
        snapshot=OrderSnapshot(
            order_id="master-oid-copy-l1",
            symbol="BTC_USDT",
            side=1,
            order_type=5,
            vol=3.0,
            deal_vol=0.0,
            price=72770.4,
            state=3,
        ),
        changes={},
    )

    asyncio.get_event_loop().run_until_complete(copier.handle_order_event(ev))

    rest.set_leverage.assert_awaited_once()
    lev_kwargs = rest.set_leverage.await_args.kwargs
    assert lev_kwargs["leverage"] == 1
    assert copier.links["master-oid-copy-l1"]["S1"] == "slave-oid-copy-l1"


def test_copier_runtime_tpsl_by_symbol_fallback_syncs_active_open():
    class DummyRest:
        async def change_tpsl(self, token, order_id, sl, tp, proxy):
            return {"success": True}

    rest = DummyRest()
    rest.change_tpsl = AsyncMock(return_value={"success": True})

    slave = Wallet(name="S1", token="slave-token", tp_percent=2.0, sl_percent=2.0)
    copier = Copier(rest, [slave])
    master_oid = "master-oid-active"

    copier.links[master_oid] = {"S1": "slave-oid-active"}
    copier._slave_meta[master_oid] = {"S1": {"copy_tp_sl_from_master": False}}
    copier._active_master_open_oid[("BTC_USDT", 1)] = master_oid

    asyncio.get_event_loop().run_until_complete(
        copier.sync_runtime_tpsl_by_symbol("BTC_USDT", 1, sl=70000.0, tp=None)
    )

    rest.change_tpsl.assert_awaited_once()
    args = rest.change_tpsl.await_args[0]
    assert args[0] == "slave-token"
    assert args[1] == "slave-oid-active"
    assert args[2] == 70000.0
    assert args[3] is None


def test_copier_runtime_tpsl_copy_mode_rebases_by_slave_entry():
    class DummyRest:
        async def change_tpsl(self, token, order_id, sl, tp, proxy):
            return {"success": True}

    rest = DummyRest()
    rest.change_tpsl = AsyncMock(return_value={"success": True})

    slave = Wallet(name="S1", token="slave-token", mode="copy")
    copier = Copier(rest, [slave])
    master_oid = "master-oid-copy-rebase"

    copier.links[master_oid] = {"S1": "slave-oid-copy-rebase"}
    copier._slave_meta[master_oid] = {
        "S1": {
            "mode": "copy",
            "entry_price": 101.0,
            "copy_tp_sl_from_master": True,
        }
    }
    copier._active_master_open_oid[("BTC_USDT", 1)] = master_oid
    copier._master_open_meta[master_oid] = ("BTC_USDT", 1)
    copier._master_open_entry_price[master_oid] = 100.0

    asyncio.get_event_loop().run_until_complete(
        copier.sync_runtime_tpsl_by_symbol("BTC_USDT", 1, sl=99.75, tp=100.25)
    )

    rest.change_tpsl.assert_awaited_once()
    args = rest.change_tpsl.await_args[0]
    assert args[0] == "slave-token"
    assert args[1] == "slave-oid-copy-rebase"
    assert abs(float(args[2]) - 100.7475) < 1e-9
    assert abs(float(args[3]) - 101.2525) < 1e-9


def test_trader_extract_tpsl_from_status_normalizes_values():
    master = Wallet(name="MASTER", token="master-token")
    slave = Wallet(name="S1", token="slave-token")
    trader = Trader(master, [slave])

    sl, tp = trader._extract_tpsl_from_status(
        {"success": True, "data": {"stopLossPrice": "70000", "takeProfitPrice": "73000"}}
    )
    assert sl == 70000.0
    assert tp == 73000.0

    sl2, tp2 = trader._extract_tpsl_from_status(
        {"success": True, "data": {"stopLossPrice": 0, "takeProfitPrice": 0}}
    )
    assert sl2 is None
    assert tp2 is None


def test_trader_extract_tpsl_from_open_positions_matches_symbol_and_side():
    master = Wallet(name="MASTER", token="master-token")
    slave = Wallet(name="S1", token="slave-token")
    trader = Trader(master, [slave])

    sl, tp = trader._extract_tpsl_from_open_positions(
        {
            "success": True,
            "data": [
                {
                    "symbol": "BTC_USDT",
                    "positionType": 1,
                    "holdVol": 4,
                    "stopLossPrice": "70000",
                    "takeProfitPrice": "73000",
                }
            ],
        },
        symbol="BTC_USDT",
        open_side=1,
    )
    assert sl == 70000.0
    assert tp == 73000.0

    sl2, tp2 = trader._extract_tpsl_from_open_positions(
        {
            "success": True,
            "data": [
                {
                    "symbol": "BTC_USDT",
                    "positionType": 3,
                    "holdVol": 2,
                    "stopLossPrice": "69000",
                    "takeProfitPrice": "71000",
                }
            ],
        },
        symbol="BTC_USDT",
        open_side=1,
    )
    assert sl2 is None
    assert tp2 is None


def test_trader_extract_tpsl_from_stop_orders_prefers_latest_active_match():
    master = Wallet(name="MASTER", token="master-token")
    slave = Wallet(name="S1", token="slave-token")
    trader = Trader(master, [slave])

    sl, tp = trader._extract_tpsl_from_stop_orders(
        {
            "success": True,
            "data": [
                {
                    "symbol": "BTC_USDT",
                    "positionType": 1,
                    "isFinished": 1,
                    "stopLossPrice": "65000",
                    "takeProfitPrice": "75000",
                    "updateTime": 100,
                },
                {
                    "symbol": "BTC_USDT",
                    "positionType": 3,
                    "isFinished": 0,
                    "stopLossPrice": "68000",
                    "takeProfitPrice": "72000",
                    "updateTime": 200,
                },
                {
                    "symbol": "BTC_USDT",
                    "positionType": 1,
                    "isFinished": 0,
                    "stopLossPrice": "70000",
                    "takeProfitPrice": "73000",
                    "updateTime": 300,
                },
                {
                    "symbol": "BTC_USDT",
                    "positionType": 1,
                    "isFinished": 0,
                    "stopLossPrice": "70500",
                    "takeProfitPrice": "73500",
                    "updateTime": 400,
                },
            ],
        },
        symbol="BTC_USDT",
        open_side=1,
    )

    assert sl == 70500.0
    assert tp == 73500.0


def test_trader_extract_tpsl_from_stop_orders_returns_none_when_only_finished():
    master = Wallet(name="MASTER", token="master-token")
    slave = Wallet(name="S1", token="slave-token")
    trader = Trader(master, [slave])

    sl, tp = trader._extract_tpsl_from_stop_orders(
        {
            "success": True,
            "data": [
                {
                    "symbol": "BTC_USDT",
                    "positionType": 1,
                    "isFinished": 1,
                    "stopLossPrice": "70000",
                    "takeProfitPrice": "73000",
                }
            ],
        },
        symbol="BTC_USDT",
        open_side=1,
    )

    assert sl is None
    assert tp is None


def test_trader_extract_tpsl_from_stop_orders_uses_position_id_even_if_finished():
    master = Wallet(name="MASTER", token="master-token")
    slave = Wallet(name="S1", token="slave-token")
    trader = Trader(master, [slave])

    sl, tp = trader._extract_tpsl_from_stop_orders(
        {
            "success": True,
            "data": [
                {
                    "symbol": "BTC_USDT",
                    "positionType": 1,
                    "positionId": "old-1",
                    "isFinished": 1,
                    "stopLossPrice": "68000",
                    "takeProfitPrice": "71000",
                    "updateTime": 100,
                },
                {
                    "symbol": "BTC_USDT",
                    "positionType": 1,
                    "positionId": "active-42",
                    "isFinished": 1,
                    "stopLossPrice": "70000",
                    "takeProfitPrice": "73000",
                    "updateTime": 200,
                },
            ],
        },
        symbol="BTC_USDT",
        open_side=1,
        current_position_id="active-42",
    )

    assert sl == 70000.0
    assert tp == 73000.0


def test_trader_extract_open_position_view_returns_position_id_and_tpsl():
    master = Wallet(name="MASTER", token="master-token")
    slave = Wallet(name="S1", token="slave-token")
    trader = Trader(master, [slave])

    pos_id, sl, tp = trader._extract_open_position_view(
        {
            "success": True,
            "data": [
                {
                    "symbol": "BTC_USDT",
                    "positionType": 1,
                    "positionId": "1328114025",
                    "holdVol": 4,
                    "stopLossPrice": "70000",
                    "takeProfitPrice": "73000",
                }
            ],
        },
        symbol="BTC_USDT",
        open_side=1,
    )

    assert pos_id == "1328114025"
    assert sl == 70000.0
    assert tp == 73000.0


def test_trader_position_update_syncs_runtime_tpsl_by_symbol():
    master = Wallet(name="MASTER", token="master-token")
    slave = Wallet(name="S1", token="slave-token")
    trader = Trader(master, [slave])
    trader.copier.sync_runtime_tpsl_by_symbol = AsyncMock()  # type: ignore[assignment]

    asyncio.get_event_loop().run_until_complete(
        trader._on_master_position_update(
            {
                "symbol": "BTC_USDT",
                "side": "long",
                "stop_loss": "70000",
                "take_profit": "73000",
            }
        )
    )

    trader.copier.sync_runtime_tpsl_by_symbol.assert_awaited_once_with(
        "BTC_USDT",
        1,
        70000.0,
        73000.0,
    )


def test_trader_tpsl_poll_waits_for_copier_meta_race():
    master = Wallet(name="MASTER", token="master-token")
    slave = Wallet(name="S1", token="slave-token")
    trader = Trader(master, [slave])

    trader.rest.get_order_status = AsyncMock(return_value={"success": True, "data": {}})  # type: ignore[assignment]
    trader.rest.get_open_positions = AsyncMock(return_value={"success": True, "data": []})  # type: ignore[assignment]
    trader.rest.get_stop_orders = AsyncMock(return_value={"success": True, "data": []})  # type: ignore[assignment]

    master_oid = "master-race-1"

    async def _run() -> None:
        trader._ensure_master_tpsl_poll(master_oid)
        poll_task = trader._master_tpsl_poll_tasks.get(master_oid)
        assert poll_task is not None

        # До появления meta задача не должна завершаться мгновенно.
        await asyncio.sleep(0.6)
        assert poll_task is not None and not poll_task.done()

        trader.copier._master_open_meta[master_oid] = ("BTC_USDT", 1)
        trader.copier._active_master_open_oid[("BTC_USDT", 1)] = master_oid

        await asyncio.sleep(1.1)
        assert trader.rest.get_order_status.await_count >= 1

        poll_task.cancel()
        await asyncio.gather(poll_task, return_exceptions=True)

    asyncio.get_event_loop().run_until_complete(_run())
