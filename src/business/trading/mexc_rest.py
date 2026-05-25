from __future__ import annotations
import asyncio
from typing import Any, Dict, Optional

from . import order_v2 # type: ignore # твой файл order_v2.py

class MexcRest:
    """
    Асинхронная обертка над order_v2 (который синхронный).
    """
    async def warmup(self, proxy: Optional[str] = None) -> None:
        await asyncio.to_thread(order_v2.warmup_session, proxy)

    async def place_market(
        self,
        token: str,
        symbol: str,
        side_code: int,
        vol: int,
        external_oid: str,
        proxy: Optional[str],
        market_type: int = 2,
        leverage: Optional[int] = None,
    ):
        return await asyncio.to_thread(
            order_v2.place_market,
            token,
            symbol,
            side_code,
            vol,
            external_oid,
            proxy,
            market_type,
            leverage,
        )

    async def place_limit_with_tpsl(
        self,
        token: str,
        symbol: str,
        side_open: str,
        price,
        vol: int,
        leverage: int,
        tp_price=None,
        sl_price=None,
        external_oid: Optional[str] = None,
        price_protect=0,
        proxy: Optional[str] = None,
    ):
        return await asyncio.to_thread(
            order_v2.place_limit_with_tpsl,
            token, symbol, side_open, price, vol, leverage, tp_price, sl_price, external_oid, price_protect, proxy
        )

    async def cancel_by_external_oid(self, token: str, symbol: str, external_oid: str, proxy: Optional[str]):
        return await asyncio.to_thread(order_v2.cancel_by_external_oid, token, symbol, external_oid, proxy)

    async def cancel_orders_by_ids(self, token: str, order_ids: list[str], proxy: Optional[str]):
        return await asyncio.to_thread(order_v2.cancel_orders_by_ids, token, order_ids, proxy)

    async def change_tpsl(self, token: str, order_id: str, sl: Optional[float], tp: Optional[float], proxy: Optional[str]):
        return await asyncio.to_thread(order_v2.change_tpsl_on_order, token, order_id, sl, tp, 1, 1, proxy)

    async def get_order_status(self, token: str, order_id: str, proxy: Optional[str]) -> Dict[str, Any]:
        return await asyncio.to_thread(order_v2.get_order_status, token, order_id, proxy)

    async def get_order_deals(self, token: str, order_id: str, proxy: Optional[str]) -> Dict[str, Any]:
        return await asyncio.to_thread(order_v2.get_order_deals, token, order_id, proxy)

    async def get_open_positions(
        self,
        token: str,
        symbol: Optional[str] = None,
        proxy: Optional[str] = None,
    ) -> Dict[str, Any]:
        return await asyncio.to_thread(order_v2.get_open_positions, token, symbol, proxy)

    async def get_stop_orders(
        self,
        token: str,
        symbol: Optional[str] = None,
        proxy: Optional[str] = None,
    ) -> Dict[str, Any]:
        return await asyncio.to_thread(order_v2.get_stop_orders, token, symbol, proxy)

    async def get_contract_detail(
        self,
        symbol: str,
        proxy: Optional[str] = None,
    ) -> Dict[str, Any]:
        return await asyncio.to_thread(order_v2.get_contract_detail, symbol, proxy)

    async def vol_for_usdt(
        self,
        symbol: str,
        usdt: float,
        price: float,
        leverage: Optional[int] = None,
        proxy: Optional[str] = None,
    ) -> int:
        detail = await asyncio.to_thread(order_v2.get_contract_detail, symbol, proxy)
        if not detail:
            raise RuntimeError(f"contract detail not found for symbol={symbol}")
        contract_size = detail.get("contractSize")
        min_vol = detail.get("minVol")
        if contract_size is None or min_vol is None:
            raise RuntimeError(f"invalid contract detail for symbol={symbol}: {detail}")

        # amount в UI трактуем как маржу в USDT.
        # Для расчета контрактов переводим её в номинал через плечо.
        lev = int(leverage or 1)
        if lev < 1:
            lev = 1
        target_notional = float(usdt) * float(lev)

        vol = await asyncio.to_thread(
            order_v2.vol_for_notional,
            target_notional,
            float(price),
            contract_size,
            int(min_vol),
        )
        return int(vol)

    async def set_leverage(
        self,
        token: str,
        symbol: str,
        leverage: int,
        proxy: Optional[str] = None,
    ):
        return await asyncio.to_thread(
            order_v2.set_leverage,
            token,
            symbol,
            leverage,
            proxy,
        )