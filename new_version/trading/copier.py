from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Dict, Optional, Tuple

from .models import Wallet, OrderEvent
from .mexc_rest import MexcRest


class Copier:
    """
    Отвечает ТОЛЬКО за копирование: create / tpsl / cancel.
    """

    def __init__(self, rest: MexcRest, slaves: list[Wallet]):
        self.rest = rest
        self.slaves = slaves

        # master_oid -> slave_name -> slave_order_id
        self.links: Dict[str, Dict[str, str]] = {}
        self._cancel_sent: Dict[str, Dict[str, bool]] = {}

        # master_oid -> slave_name -> meta
        self._slave_meta: Dict[str, Dict[str, dict]] = {}

    async def handle_order_event(self, ev: OrderEvent) -> None:
        snap = ev.snapshot
        master_oid = snap.order_id

        if ev.type == "NEW":
            await self._copy_new_order(ev)

        if ev.type == "UPDATE":
            if "takeProfitPrice" in ev.changes or "stopLossPrice" in ev.changes:
                await self._sync_tpsl(master_oid, snap.stop_loss, snap.take_profit)

            # отмена/реджект мастера -> отменить все слейвы
            if snap.state in (3, 4):
                await self._cancel_all_slaves(master_oid)

    def _resolve_entry_price(self, snap) -> Optional[float]:
        return snap.price or snap.deal_avg_price

    async def _calc_slave_volume(
        self,
        slave: Wallet,
        symbol: str,
        master_vol: float,
        price: float,
    ) -> int:
        # приоритет: фиксированная сумма входа > qty_scale
        if slave.entry_amount_usdt is not None and slave.entry_amount_usdt > 0:
            vol = await self.rest.vol_for_usdt(
                symbol=symbol,
                usdt=float(slave.entry_amount_usdt),
                price=float(price),
                proxy=slave.proxy,
            )
            return max(1, int(vol))

        return max(1, int(master_vol * slave.qty_scale))

    def _calc_tpsl(
        self,
        side: int,
        entry_price: float,
        sl_pct: Optional[float],
        tp_pct: Optional[float],
    ) -> Tuple[Optional[float], Optional[float]]:
        sl = None
        tp = None

        if side == 1:  # long open
            if tp_pct is not None:
                tp = entry_price * (1.0 + tp_pct / 100.0)
            if sl_pct is not None:
                sl = entry_price * (1.0 - sl_pct / 100.0)

        elif side == 3:  # short open
            if tp_pct is not None:
                tp = entry_price * (1.0 - tp_pct / 100.0)
            if sl_pct is not None:
                sl = entry_price * (1.0 + sl_pct / 100.0)

        return sl, tp

    async def _copy_new_order(self, ev: OrderEvent) -> None:
        snap = ev.snapshot
        master_oid = snap.order_id

        self.links.setdefault(master_oid, {})
        self._cancel_sent.setdefault(master_oid, {})
        self._slave_meta.setdefault(master_oid, {})

        symbol = snap.symbol
        side = snap.side
        otype = snap.order_type

        # vol у MEXC в WS может быть float, но REST часто принимает int
        base_vol = float(snap.vol or 0)
        if base_vol <= 0:
            return

        side_map = {
            1: "LONG_OPEN",
            3: "SHORT_OPEN",
            2: "SHORT_CLOSE",
            4: "LONG_CLOSE",
        }
        side_label = side_map.get(side)
        if side_label is None:
            return

        for slave in self.slaves:
            ext_oid = f"copy_{master_oid}_{slave.name}"

            try:
                # 1) задержка
                if slave.delay_sec > 0:
                    await asyncio.sleep(slave.delay_sec)

                # 2) цена входа для расчета объема и TP/SL
                entry_price = self._resolve_entry_price(snap)

                # Для fixed USDT нужен price
                if slave.entry_amount_usdt is not None and entry_price is None:
                    print(
                        f"[COPIER] skip slave={slave.name} symbol={symbol} "
                        f"reason=no entry price for entry_amount_usdt"
                    )
                    continue

                # 3) расчет объема
                if slave.entry_amount_usdt is not None:
                    vol_scaled = await self._calc_slave_volume(
                        slave=slave,
                        symbol=symbol,
                        master_vol=base_vol,
                        price=float(entry_price),
                    )
                else:
                    vol_scaled = max(1, int(base_vol * slave.qty_scale))

                # 4) применяем leverage, если REST-метод есть
                if slave.leverage:
                    try:
                        await self.rest.set_leverage(
                            token=slave.token,
                            symbol=symbol,
                            leverage=int(slave.leverage),
                            proxy=slave.proxy,
                        )
                    except Exception as e:
                        print(
                            f"[COPIER] set_leverage failed slave={slave.name} "
                            f"symbol={symbol} leverage={slave.leverage} err={e}"
                        )

                # 5) рассчитываем TP/SL
                tp_price: Optional[float] = None
                sl_price: Optional[float] = None

                if slave.copy_tp_sl_from_master:
                    tp_price = snap.take_profit
                    sl_price = snap.stop_loss
                elif entry_price is not None and side in (1, 3):
                    sl_price, tp_price = self._calc_tpsl(
                        side=side,
                        entry_price=float(entry_price),
                        sl_pct=slave.sl_percent,
                        tp_pct=slave.tp_percent,
                    )

                print(
                    f"[COPIER] SEND -> slave={slave.name} symbol={symbol} side={side} "
                    f"otype={otype} vol={vol_scaled} price={entry_price} tp={tp_price} sl={sl_price}"
                )

                # 6) отправка ордера
                if otype == 1:
                    # limit
                    if entry_price is None:
                        print(
                            f"[COPIER] skip slave={slave.name} symbol={symbol} "
                            f"reason=no price for limit order"
                        )
                        continue

                    leverage = slave.leverage or 20

                    resp = await self.rest.place_limit_with_tpsl(
                        token=slave.token,
                        symbol=symbol,
                        side_open=side_label,
                        price=Decimal(str(entry_price)),
                        vol=vol_scaled,
                        leverage=leverage,
                        tp_price=Decimal(str(tp_price)) if tp_price is not None else None,
                        sl_price=Decimal(str(sl_price)) if sl_price is not None else None,
                        external_oid=ext_oid,
                        price_protect=0,
                        proxy=slave.proxy,
                    )
                    print(f"[COPIER] RESP <- slave={slave.name} resp={resp}")
                else:
                    # market
                    resp = await self.rest.place_market(
                        token=slave.token,
                        symbol=symbol,
                        side_code=int(side),
                        vol=vol_scaled,
                        external_oid=ext_oid,
                        proxy=slave.proxy,
                    )

                # 7) попытка достать orderId из ответа
                slave_oid = None
                if isinstance(resp, dict):
                    d = resp.get("data")
                    if isinstance(d, dict) and d.get("orderId"):
                        slave_oid = str(d["orderId"])
                    elif isinstance(d, list) and d and isinstance(d[0], dict) and d[0].get("orderId"):
                        slave_oid = str(d[0]["orderId"])

                if slave_oid:
                    self.links[master_oid][slave.name] = slave_oid
                    self._slave_meta[master_oid][slave.name] = {
                        "side": side,
                        "entry_price": float(entry_price) if entry_price is not None else None,
                        "tp_percent": slave.tp_percent,
                        "sl_percent": slave.sl_percent,
                        "copy_tp_sl_from_master": bool(slave.copy_tp_sl_from_master),
                    }

                    # Для market ордера TP/SL применяем отдельным запросом после открытия
                    if otype != 1 and (tp_price is not None or sl_price is not None):
                        try:
                            await self.rest.change_tpsl(
                                slave.token,
                                slave_oid,
                                sl_price,
                                tp_price,
                                slave.proxy,
                            )
                        except Exception as e:
                            print(
                                f"[COPIER] post-market change_tpsl failed "
                                f"slave={slave.name} symbol={symbol} order_id={slave_oid} err={e}"
                            )

            except Exception as e:
                print(
                    f"[COPIER][_copy_new_order] slave={slave.name} symbol={symbol} side={side} "
                    f"otype={otype} proxy={slave.proxy} err={e}"
                )

    async def _sync_tpsl(self, master_oid: str, sl: Optional[float], tp: Optional[float]) -> None:
        mapping = self.links.get(master_oid) or {}
        meta_map = self._slave_meta.get(master_oid) or {}

        for slave in self.slaves:
            slave_oid = mapping.get(slave.name)
            if not slave_oid:
                continue

            meta = meta_map.get(slave.name, {})
            copy_from_master = bool(meta.get("copy_tp_sl_from_master"))
            tp_percent = meta.get("tp_percent")
            sl_percent = meta.get("sl_percent")
            side = meta.get("side")
            entry_price = meta.get("entry_price")

            try:
                # режим 1: копировать TP/SL мастера как есть
                if copy_from_master:
                    await self.rest.change_tpsl(slave.token, slave_oid, sl, tp, slave.proxy)
                    continue

                # режим 2: держать собственный TP/SL по %
                if entry_price is not None and side in (1, 3):
                    calc_sl, calc_tp = self._calc_tpsl(
                        side=int(side),
                        entry_price=float(entry_price),
                        sl_pct=sl_percent,
                        tp_pct=tp_percent,
                    )
                    await self.rest.change_tpsl(slave.token, slave_oid, calc_sl, calc_tp, slave.proxy)

            except Exception:
                pass

    async def _cancel_all_slaves(self, master_oid: str) -> None:
        mapping = self.links.get(master_oid) or {}
        sent = self._cancel_sent.setdefault(master_oid, {})

        for slave in self.slaves:
            if sent.get(slave.name):
                continue

            slave_oid = mapping.get(slave.name)
            if not slave_oid:
                continue

            try:
                await self.rest.cancel_orders_by_ids(slave.token, [slave_oid], slave.proxy)
                sent[slave.name] = True
            except Exception:
                pass