from __future__ import annotations
import asyncio
import hashlib
from typing import Any, Dict, Optional

from .models import Wallet, OrderEvent, Fill, PositionClosed
from .event_bus import EventBus
from .mexc_rest import MexcRest
from .mexc_ws import MexcWsListener
from .copier import Copier
from .pnl_ledger import PnLLedger

def _safe_float(v: Any) -> Optional[float]:
    try:
        return float(v)
    except Exception:
        return None

class Trader:
    """
    Публичный API (как у коллеги по смыслу):
      - open_socket()
      - close_socket()
      - stop_all_trades()
      - cancel_all_orders()
      - on_order(cb)
      - on_close(cb)
      + (опционально) on_fill(cb)
    """
    def __init__(self, master: Wallet, slaves: list[Wallet]):
        self.master = master
        self.slaves = slaves

        self.bus = EventBus()
        self.rest = MexcRest()
        self.copier = Copier(self.rest, slaves)

        self._ws = MexcWsListener(master, on_event=self._on_master_order_event)

        # PnL: отдельный ledger на каждый кошелек
        self.ledgers: Dict[str, PnLLedger] = {master.name: PnLLedger()}
        for s in slaves:
            self.ledgers[s.name] = PnLLedger()

        # дедуп fills: wallet_name -> set(fill_key)
        self._seen_fills: Dict[str, set[str]] = {w.name: set() for w in [master, *slaves]}

        self._tasks: list[asyncio.Task] = []

    # ---- подписки ----
    def on_order(self, cb) -> None:
        self.bus.on("order", cb)

    def on_fill(self, cb) -> None:
        self.bus.on("fill", cb)

    def on_close(self, cb) -> None:
        self.bus.on("close", cb)

    # ---- управление ----
    async def open_socket(self) -> None:
        await self.bus.start()
        await self.rest.warmup(self.master.proxy)
        for s in self.slaves:
            await self.rest.warmup(s.proxy)

        # внутренние обработчики
        self.bus.on("order", self.copier.handle_order_event)
        self.bus.on("order", self._pnl_from_order_event)

        await self._ws.open()

        task = asyncio.create_task(self._ws.run())
        task.add_done_callback(lambda t: print("[WS TASK DONE]", repr(t.exception())))
        self._tasks.append(task)

    async def close_socket(self) -> None:
        await self._ws.close()
        for t in self._tasks:
            t.cancel()
        self._tasks.clear()
        await self.bus.stop()

    async def cancel_all_orders(self) -> None:
        """
        ВАЖНО: без эндпоинта "получить все активные ордера" мы можем отменять только те,
        что знаем (через copier.links). Это уже полезно как "убить то, что создал бот".
        """
        for master_oid, mapping in list(self.copier.links.items()):
            for slave in self.slaves:
                slave_oid = mapping.get(slave.name)
                if not slave_oid:
                    continue
                try:
                    await self.rest.cancel_orders_by_ids(slave.token, [slave_oid], slave.proxy)
                except Exception:
                    pass

    async def stop_all_trades(self) -> None:
        """
        В твоей текущей базе это:
          1) отменить известные ордера бота
          2) закрыть сокет (остановить копирование)
        Закрытие позиций "по рынку" можно добавить, когда появится endpoint positions.
        """
        await self.cancel_all_orders()
        await self.close_socket()

    # ---- внутренняя логика ----
    async def _on_master_order_event(self, ev: OrderEvent) -> None:
        # 1) транслируем событие наружу (для логов/БД/наблюдения)
        await self.bus.emit("order", ev)

    async def _pnl_from_order_event(self, ev: OrderEvent) -> None:
        """
        PnL триггерим на рост dealVol:
          - дергаем REST get_order_deals по мастеру
          - и по слейвам (если уже знаем slave_order_id)
        """
        if "dealVol" not in ev.changes:
            return

        old, new = ev.changes["dealVol"]
        old_f = _safe_float(old) or 0.0
        new_f = _safe_float(new) or 0.0
        if new_f <= old_f:
            return

        # мастер fills
        await self._fetch_and_apply_deals(wallet=self.master, order_id=ev.snapshot.order_id, side=ev.snapshot.side)

        # слейвы fills (если уже связали orderId)
        master_oid = ev.snapshot.order_id
        mapping = self.copier.links.get(master_oid) or {}
        for s in self.slaves:
            soid = mapping.get(s.name)
            if soid:
                await self._fetch_and_apply_deals(wallet=s, order_id=soid, side=ev.snapshot.side)

    async def _fetch_and_apply_deals(self, wallet: Wallet, order_id: str, side: int) -> None:
        try:
            resp = await self.rest.get_order_deals(wallet.token, order_id, wallet.proxy)
        except Exception:
            return

        deals = self._parse_deals(resp)
        if not deals:
            return

        for d in deals:
            price = _safe_float(d.get("price") or d.get("dealPrice") or d.get("tradePrice"))
            qty = _safe_float(d.get("vol") or d.get("qty") or d.get("volume") or d.get("dealVol"))
            fee = _safe_float(d.get("fee") or d.get("feeAmount") or 0) or 0.0
            ts = d.get("createTime") or d.get("ts") or d.get("time")

            if price is None or qty is None or qty <= 0:
                continue

            fill_id = str(d.get("id") or d.get("dealId") or d.get("tradeId") or "")
            if not fill_id:
                # дедуп по хэшу (price/qty/ts)
                base = f"{order_id}|{price}|{qty}|{ts}"
                fill_id = hashlib.md5(base.encode("utf-8")).hexdigest()

            if fill_id in self._seen_fills[wallet.name]:
                continue
            self._seen_fills[wallet.name].add(fill_id)

            symbol = str(d.get("symbol") or d.get("contract") or d.get("symbolName") or "")
            if not symbol:
                # если в deal нет symbol, можно оставить пустым — но лучше не надо
                # тут минимально: берем из ответа если есть
                symbol = str(resp.get("symbol") or resp.get("data", {}).get("symbol") or "")

            fill = Fill(
                wallet=wallet,
                symbol=symbol,
                side=int(side),
                qty=float(qty),
                price=float(price),
                fee=float(fee),
                ts_ms=int(ts) if ts is not None and str(ts).isdigit() else None,
                fill_id=fill_id,
                raw=d,
            )

            await self.bus.emit("fill", fill)

            ledger = self.ledgers[wallet.name]
            closed = ledger.process_fill(
                symbol=fill.symbol,
                side=fill.side,
                qty=fill.qty,
                price=fill.price,
                fee=fill.fee,
                leverage=wallet.leverage,
            )
            if closed:
                await self.bus.emit("close", PositionClosed(
                    type="POSITION_CLOSED",
                    wallet=wallet,
                    symbol=closed["symbol"],
                    direction=closed["direction"],
                    qty_closed=closed["qty_closed"],
                    entry_avg=closed["entry_avg"],
                    exit_avg=closed["exit_avg"],
                    realized_pnl=closed["realized_pnl"],
                    fees=closed["fees"],
                    roi=closed["roi"],
                ))

    @staticmethod
    def _parse_deals(resp: Dict[str, Any]) -> list[Dict[str, Any]]:
        """
        Очень “толерантный” парсер: формат API иногда разный.
        """
        if not isinstance(resp, dict):
            return []
        data = resp.get("data")

        # варианты: data=list
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]

        # варианты: data=dict с массивом внутри
        if isinstance(data, dict):
            for k in ("records", "items", "deals", "dealDetails", "list"):
                v = data.get(k)
                if isinstance(v, list):
                    return [x for x in v if isinstance(x, dict)]

        # иногда всё прямо в resp
        for k in ("records", "items", "deals"):
            v = resp.get(k)
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]

        return []