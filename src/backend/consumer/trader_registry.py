"""
TraderRegistry — менеджер экземпляров Trader по user_id.

Каждый пользователь имеет один Trader (master + slaves).
Запуск: start() → Trader.open_socket() → начинает слушать MEXC WS мастера
          и копировать ордера на слейвов.
Остановка: stop() → Trader.stop_all_trades() → отменяет известные ордера + закрывает WS.

Коллбеки on_order / on_fill / on_close сохраняют результаты в БД.
Фронт читает данные через GET /api/orders, /api/fills, /api/positions.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Dict, Optional

from src.business.trading.models import Fill, OrderEvent, PositionClosed, Wallet
from src.business.trading.trader import Trader
from src.backend.db.repository import save_signal, save_fill, save_closed_position

log = logging.getLogger(__name__)

_SIDE_MAP = {1: "buy", 2: "sell", 3: "sell", 4: "buy"}
_TYPE_MAP = {1: "limit"}


class TraderRegistry:
    def __init__(self) -> None:
        # user_id → активный Trader
        self._traders: Dict[str, Trader] = {}

    async def start(self, user_id: str, master: Wallet, slaves: list[Wallet]) -> Trader:
        """
        Запускает Trader для user_id.
        Если торговец уже запущен — возвращает существующий без перезапуска.
        """
        if user_id in self._traders:
            log.warning("TraderRegistry.start: trader for user=%s already running", user_id)
            return self._traders[user_id]

        t = Trader(master, slaves)
        # Регистрируем ДО await, чтобы параллельный вызов сразу видел запись
        # и не создал второй экземпляр трейдера для того же user_id.
        self._traders[user_id] = t

        def _on_order(ev: OrderEvent):
            asyncio.create_task(save_signal(
                user_id=user_id,
                symbol=ev.snapshot.symbol,
                side=_SIDE_MAP.get(ev.snapshot.side, "buy"),
                type=_TYPE_MAP.get(ev.snapshot.order_type, "market"),
                price=ev.snapshot.price,
                vol=ev.snapshot.vol,
                deal_vol=ev.snapshot.deal_vol,
                deal_avg_price=ev.snapshot.deal_avg_price,
                state=ev.snapshot.state,
                order_id=ev.snapshot.order_id,
                status=ev.type,
            ))
            log.info("ORDER %s | user=%s %s %s", ev.type, user_id, ev.snapshot.symbol, ev.snapshot.order_id)

        def _on_fill(f: Fill):
            log.info("FILL  | user=%s %s %s qty=%s @%s", user_id, f.wallet.name, f.symbol, f.qty, f.price)
            asyncio.create_task(save_fill(
                user_id=user_id,
                wallet_name=f.wallet.name,
                symbol=f.symbol,
                side=f.side,
                qty=f.qty,
                price=f.price,
                fee=f.fee,
                fill_id=f.fill_id or None,
                ts_ms=f.ts_ms,
            ))

        def _on_close(c: PositionClosed):
            log.info("CLOSE | user=%s %s %s pnl=%s fees=%s", user_id, c.wallet.name, c.symbol, c.realized_pnl, c.fees)
            asyncio.create_task(save_closed_position(
                user_id=user_id,
                wallet_name=c.wallet.name,
                symbol=c.symbol,
                direction=c.direction,
                qty_closed=c.qty_closed,
                entry_avg=c.entry_avg,
                exit_avg=c.exit_avg,
                realized_pnl=c.realized_pnl,
                fees=c.fees,
                roi=c.roi,
            ))

        t.on_order(_on_order)
        t.on_fill(_on_fill)
        t.on_close(_on_close)

        try:
            await t.open_socket()
        except Exception:
            self._traders.pop(user_id, None)
            raise
        slave_names = ", ".join(s.name for s in slaves)
        log.info("TraderRegistry: started trader user=%s master=%s slaves=%d [%s]",
                 user_id, master.name, len(slaves), slave_names)
        return t

    async def stop(self, user_id: str) -> None:
        """Останавливает Trader: отменяет ордера, закрывает WS-соединение."""
        t = self._traders.pop(user_id, None)
        if t is None:
            log.warning("TraderRegistry.stop: no trader for user=%s", user_id)
            return
        await t.stop_all_trades()
        log.info("TraderRegistry: stopped trader for user=%s", user_id)

    async def stop_all(self) -> None:
        """Останавливает всех активных трейдеров (вызывается при shutdown Consumer)."""
        for uid in list(self._traders):
            await self.stop(uid)

    def get(self, user_id: str) -> Optional[Trader]:
        """Возвращает активный Trader или None."""
        return self._traders.get(user_id)
