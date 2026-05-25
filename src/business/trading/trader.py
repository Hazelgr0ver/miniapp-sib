from __future__ import annotations
import asyncio
import hashlib
import time
from typing import Any, Dict, Optional

import logging

from .models import Wallet, OrderEvent, Fill, PositionClosed
from .event_bus import EventBus
from .mexc_rest import MexcRest
from .mexc_ws import MexcWsListener
from .copier import Copier
from .pnl_ledger import PnLLedger

log = logging.getLogger(__name__)

def _safe_float(v: Any) -> Optional[float]:
    try:
        return float(v)
    except Exception:
        return None


def _is_truthy(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    s = str(v or "").strip().lower()
    return s in {"1", "true", "yes", "y", "done", "finished", "closed"}

class Trader:
    """
    Публичный API (как у коллеги по смыслу):
      - open_socket()
      - close_socket()
      - stop_all_trades()
      - cancel_all_orders()
            - close_all_positions()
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

        self._ws = MexcWsListener(
            master,
            on_event=self._on_master_order_event,
            on_position_update=self._on_master_position_update,
        )

        # PnL: отдельный ledger на каждый кошелек
        self.ledgers: Dict[str, PnLLedger] = {master.name: PnLLedger()}
        for s in slaves:
            self.ledgers[s.name] = PnLLedger()

        # дедуп fills: wallet_name -> set(fill_key)
        self._seen_fills: Dict[str, set[str]] = {w.name: set() for w in [master, *slaves]}

        # кеш contractSize (контрактов -> BTC): symbol -> float
        # MEXC BTC_USDT: 1 контракт = 0.0001 BTC, иначе PnL будет в 10000x раз больше
        self._contract_sizes: Dict[str, float] = {}

        self._tasks: list[asyncio.Task] = []
        self._slave_poll_tasks: Dict[str, asyncio.Task] = {}
        self._max_slave_delay_sec = max(
            (
                float(
                    (
                        s.delay_max_sec
                        if bool(getattr(s, "delay_enabled", False))
                        else s.delay_sec
                    )
                    or 0.0
                )
                for s in slaves
            ),
            default=0.0,
        )
        self._master_tpsl_poll_tasks: Dict[str, asyncio.Task] = {}
        self._master_tpsl_seen: Dict[str, tuple[Optional[float], Optional[float]]] = {}

    def _on_ws_task_done(self, task: asyncio.Task) -> None:
        if task.cancelled():
            log.info("[WS TASK DONE] master=%s cancelled", self.master.name)
            return

        try:
            exc = task.exception()
        except asyncio.CancelledError:
            log.info("[WS TASK DONE] master=%s cancelled", self.master.name)
            return

        if exc:
            log.error("[WS TASK DONE] master=%s exc=%r", self.master.name, exc)
        else:
            log.info("[WS TASK DONE] master=%s finished cleanly", self.master.name)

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
        task.add_done_callback(self._on_ws_task_done)
        self._tasks.append(task)
        log.info("[WS] task started for master=%s slaves=%d", self.master.name, len(self.slaves))

    async def close_socket(self) -> None:
        await self._ws.close()

        tpsl_tasks = list(self._master_tpsl_poll_tasks.values())
        for t in tpsl_tasks:
            t.cancel()
        if tpsl_tasks:
            await asyncio.gather(*tpsl_tasks, return_exceptions=True)
        self._master_tpsl_poll_tasks.clear()
        self._master_tpsl_seen.clear()

        poll_tasks = list(self._slave_poll_tasks.values())
        for t in poll_tasks:
            t.cancel()
        if poll_tasks:
            await asyncio.gather(*poll_tasks, return_exceptions=True)
        self._slave_poll_tasks.clear()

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

    @staticmethod
    def _parse_position_rows(resp: Dict[str, Any]) -> list[Dict[str, Any]]:
        if not isinstance(resp, dict):
            return []

        data = resp.get("data")
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]

        if isinstance(data, dict):
            for key in ("list", "items", "records", "positions", "rows", "resultList"):
                v = data.get(key)
                if isinstance(v, list):
                    return [x for x in v if isinstance(x, dict)]

        return []

    @staticmethod
    def _humanize_close_all_error(exc: Exception) -> str:
        text = str(exc)
        if "latin-1" in text and "can't encode character" in text:
            return "invalid token encoding: token contains non-Latin characters (for example Cyrillic)"
        return text

    async def close_all_positions(self) -> Dict[str, Any]:
        """
        Моментально закрывает ВСЕ открытые позиции у мастера и слейвов рыночными ордерами.
        """
        reports: list[Dict[str, Any]] = []
        total_attempted = 0
        total_closed = 0
        wallets = [self.master, *self.slaves]

        for wallet in wallets:
            report: Dict[str, Any] = {
                "wallet": wallet.name,
                "attempted": 0,
                "closed": 0,
                "errors": [],
            }

            try:
                positions_resp = await self.rest.get_open_positions(wallet.token, None, wallet.proxy)
            except Exception as exc:
                err_text = self._humanize_close_all_error(exc)
                report["errors"].append(f"get_open_positions failed: {err_text}")
                reports.append(report)
                continue

            rows = self._parse_position_rows(positions_resp)
            for idx, row in enumerate(rows, start=1):
                symbol = str(row.get("symbol") or row.get("contract") or "")
                if not symbol:
                    continue

                qty = _safe_float(
                    row.get("holdVol")
                    or row.get("vol")
                    or row.get("positionVol")
                    or row.get("currentQty")
                )
                if qty is None or qty <= 0:
                    continue

                open_side = self._normalize_open_side(
                    row.get("positionType")
                    or row.get("positionSide")
                    or row.get("holdSide")
                    or row.get("side")
                )
                if open_side == 1:
                    close_side = 4
                elif open_side == 3:
                    close_side = 2
                else:
                    continue

                vol = int(round(float(qty)))
                if vol <= 0:
                    continue

                report["attempted"] += 1
                total_attempted += 1

                external_oid = f"closeall_{int(time.time() * 1000)}_{wallet.name[:6]}_{idx}"[:32]

                try:
                    close_resp = await self.rest.place_market(
                        token=wallet.token,
                        symbol=symbol,
                        side_code=close_side,
                        vol=vol,
                        external_oid=external_oid,
                        proxy=wallet.proxy,
                        market_type=2,
                        leverage=None,
                    )

                    if self.copier._is_order_price_error(close_resp):
                        retry_oid = f"{external_oid[:29]}5"[:32]
                        close_resp = await self.rest.place_market(
                            token=wallet.token,
                            symbol=symbol,
                            side_code=close_side,
                            vol=vol,
                            external_oid=retry_oid,
                            proxy=wallet.proxy,
                            market_type=5,
                            leverage=None,
                        )

                    if isinstance(close_resp, dict) and close_resp.get("success") is True:
                        report["closed"] += 1
                        total_closed += 1
                        log.info(
                            "[CLOSE ALL] wallet=%s symbol=%s side=%s vol=%s closed",
                            wallet.name,
                            symbol,
                            close_side,
                            vol,
                        )
                    else:
                        code = close_resp.get("code") if isinstance(close_resp, dict) else None
                        msg = close_resp.get("message") if isinstance(close_resp, dict) else str(close_resp)
                        report["errors"].append(
                            f"{symbol}: close rejected code={code} message={msg}"
                        )
                        log.warning(
                            "[CLOSE ALL] wallet=%s symbol=%s side=%s vol=%s rejected code=%s message=%s",
                            wallet.name,
                            symbol,
                            close_side,
                            vol,
                            code,
                            msg,
                        )
                except Exception as exc:
                    report["errors"].append(f"{symbol}: close failed err={exc}")
                    log.warning(
                        "[CLOSE ALL] wallet=%s symbol=%s side=%s vol=%s failed err=%s",
                        wallet.name,
                        symbol,
                        close_side,
                        vol,
                        exc,
                    )

            reports.append(report)

        ok = all(not r.get("errors") for r in reports)
        return {
            "ok": ok,
            "attempted": total_attempted,
            "closed": total_closed,
            "wallets": reports,
        }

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

        # Фолбэк: для open-сделок отслеживаем runtime TP/SL мастера через REST,
        # т.к. MEXC не всегда шлёт ORDER UPDATE с stopLoss/takeProfit.
        if ev.type == "NEW" and int(ev.snapshot.side) in (1, 3):
            self._ensure_master_tpsl_poll(ev.snapshot.order_id)

    async def _on_master_position_update(self, upd: Dict[str, Any]) -> None:
        symbol = str(upd.get("symbol") or "")
        if not symbol:
            return

        side_hint = self._normalize_open_side(upd.get("side"))
        sl = self._normalize_tpsl(upd.get("stop_loss"))
        tp = self._normalize_tpsl(upd.get("take_profit"))

        if sl is None and tp is None:
            return

        await self.copier.sync_runtime_tpsl_by_symbol(symbol, side_hint, sl, tp)
        log.info(
            "[TPSL WS] symbol=%s side=%s sl=%s tp=%s synced",
            symbol,
            side_hint,
            sl,
            tp,
        )

    @staticmethod
    def _normalize_tpsl(v: Any) -> Optional[float]:
        try:
            out = float(v)
        except (TypeError, ValueError):
            return None
        return out if out > 0 else None

    @staticmethod
    def _normalize_open_side(v: Any) -> Optional[int]:
        try:
            code = int(v)
            if code in (1, 3):
                return code
            if code == 2:
                return 3
            if code == 4:
                return 1
        except (TypeError, ValueError):
            pass

        s = str(v or "").strip().lower()
        if "long" in s or s == "buy":
            return 1
        if "short" in s or s == "sell":
            return 3
        return None

    def _extract_tpsl_from_status(self, resp: Dict[str, Any]) -> tuple[Optional[float], Optional[float]]:
        if not isinstance(resp, dict):
            return None, None
        data = resp.get("data")
        if isinstance(data, list) and data and isinstance(data[0], dict):
            data = data[0]
        if not isinstance(data, dict):
            return None, None

        sl = self._normalize_tpsl(data.get("stopLossPrice") or data.get("stopLoss"))
        tp = self._normalize_tpsl(data.get("takeProfitPrice") or data.get("takeProfit"))
        return sl, tp

    def _extract_tpsl_from_open_positions(
        self,
        resp: Dict[str, Any],
        symbol: str,
        open_side: int,
    ) -> tuple[Optional[float], Optional[float]]:
        _, sl, tp = self._extract_open_position_view(resp, symbol, open_side)
        return sl, tp

    def _extract_open_position_view(
        self,
        resp: Dict[str, Any],
        symbol: str,
        open_side: int,
    ) -> tuple[Optional[str], Optional[float], Optional[float]]:
        if not isinstance(resp, dict):
            return None, None, None

        data = resp.get("data")
        rows: list[Dict[str, Any]] = []
        if isinstance(data, list):
            rows = [x for x in data if isinstance(x, dict)]
        elif isinstance(data, dict):
            for key in ("list", "items", "records", "positions"):
                v = data.get(key)
                if isinstance(v, list):
                    rows = [x for x in v if isinstance(x, dict)]
                    break

        for row in rows:
            sym = str(row.get("symbol") or row.get("contract") or "")
            if sym != symbol:
                continue

            qty = _safe_float(
                row.get("holdVol")
                or row.get("vol")
                or row.get("positionVol")
                or row.get("currentQty")
            )
            if qty is not None and qty <= 0:
                continue

            side_code = self._normalize_open_side(
                row.get("positionType")
                or row.get("positionSide")
                or row.get("holdSide")
                or row.get("side")
            )
            if side_code is not None and side_code != int(open_side):
                continue

            pos_id = row.get("positionId") or row.get("position_id") or row.get("id")
            pos_id_s = str(pos_id) if pos_id is not None else None

            sl = self._normalize_tpsl(row.get("stopLossPrice") or row.get("stopLoss"))
            tp = self._normalize_tpsl(row.get("takeProfitPrice") or row.get("takeProfit"))
            if sl is not None or tp is not None:
                return pos_id_s, sl, tp

            if pos_id_s:
                return pos_id_s, None, None

        return None, None, None

    def _extract_tpsl_from_stop_orders(
        self,
        resp: Dict[str, Any],
        symbol: str,
        open_side: int,
        current_position_id: Optional[str] = None,
    ) -> tuple[Optional[float], Optional[float]]:
        if not isinstance(resp, dict):
            return None, None

        data = resp.get("data")
        rows: list[Dict[str, Any]] = []
        if isinstance(data, list):
            rows = [x for x in data if isinstance(x, dict)]
        elif isinstance(data, dict):
            for key in ("list", "items", "records", "orders", "rows", "resultList"):
                v = data.get(key)
                if isinstance(v, list):
                    rows = [x for x in v if isinstance(x, dict)]
                    break

        target_pos_id = str(current_position_id) if current_position_id else None

        best_by_pos_ts = -1.0
        best_by_pos: tuple[Optional[float], Optional[float]] = (None, None)
        best_ts = -1.0
        best: tuple[Optional[float], Optional[float]] = (None, None)
        for row in rows:
            sym = str(row.get("symbol") or row.get("contract") or "")
            if sym != symbol:
                continue

            side_code = self._normalize_open_side(
                row.get("positionType")
                or row.get("positionSide")
                or row.get("holdSide")
                or row.get("side")
            )
            if side_code is not None and side_code != int(open_side):
                continue

            sl = self._normalize_tpsl(row.get("stopLossPrice") or row.get("stopLoss"))
            tp = self._normalize_tpsl(row.get("takeProfitPrice") or row.get("takeProfit"))
            if sl is None and tp is None:
                continue

            ts = _safe_float(row.get("updateTime") or row.get("createTime") or 0) or 0.0

            row_pos_id = row.get("positionId") or row.get("position_id") or row.get("id")
            row_pos_id_s = str(row_pos_id) if row_pos_id is not None else None
            if target_pos_id and row_pos_id_s == target_pos_id:
                if ts >= best_by_pos_ts:
                    best_by_pos_ts = ts
                    best_by_pos = (sl, tp)
                continue

            # Без текущего positionId оставляем только активные stop-ордера.
            if _is_truthy(row.get("isFinished") or row.get("finished")):
                continue

            if ts >= best_ts:
                best_ts = ts
                best = (sl, tp)

        if best_by_pos_ts >= 0:
            return best_by_pos
        return best

    def _ensure_master_tpsl_poll(self, master_oid: str) -> None:
        task = self._master_tpsl_poll_tasks.get(master_oid)
        if task and not task.done():
            return

        log.info("[TPSL POLL] start master_oid=%s", master_oid)

        async def _runner() -> None:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 900.0
            # EventBus dispatches order handlers in background tasks, so copier metadata
            # may appear slightly after NEW event reception.
            warmup_deadline = loop.time() + 20.0
            had_meta = False
            while loop.time() < deadline:
                meta = self.copier._master_open_meta.get(master_oid)
                if not meta:
                    if had_meta:
                        return
                    if loop.time() < warmup_deadline:
                        await asyncio.sleep(0.5)
                        continue
                    log.info("[TPSL POLL] master_oid=%s stop: no open meta", master_oid)
                    return
                had_meta = True
                symbol, open_side = meta
                if self.copier._active_master_open_oid.get((symbol, open_side)) != master_oid:
                    if loop.time() < warmup_deadline:
                        await asyncio.sleep(0.5)
                        continue
                    return

                try:
                    status = await self.rest.get_order_status(self.master.token, master_oid, self.master.proxy)
                except Exception:
                    await asyncio.sleep(1.0)
                    continue

                sl, tp = self._extract_tpsl_from_status(status)

                # Для runtime-правок TP/SL в UI чаще всего источник — позиция, не ордер.
                # Поэтому позиционные уровни считаем приоритетными.
                current_pos_id: Optional[str] = None
                try:
                    pos_resp = await self.rest.get_open_positions(self.master.token, symbol, self.master.proxy)
                    current_pos_id, p_sl, p_tp = self._extract_open_position_view(pos_resp, symbol, open_side)
                    if p_sl is not None or p_tp is not None:
                        sl, tp = p_sl, p_tp
                except Exception:
                    pass

                # Для некоторых API-профилей MEXC runtime стопы надежнее видны в stop-order list.
                try:
                    stop_resp = await self.rest.get_stop_orders(self.master.token, symbol, self.master.proxy)
                    s_sl, s_tp = self._extract_tpsl_from_stop_orders(
                        stop_resp,
                        symbol,
                        open_side,
                        current_position_id=current_pos_id,
                    )
                    if s_sl is not None or s_tp is not None:
                        sl, tp = s_sl, s_tp
                except Exception:
                    pass

                prev = self._master_tpsl_seen.get(master_oid)
                cur = (sl, tp)
                if prev != cur:
                    self._master_tpsl_seen[master_oid] = cur
                    if sl is not None or tp is not None:
                        await self.copier.sync_runtime_tpsl_by_symbol(symbol, open_side, sl, tp)
                        log.info(
                            "[TPSL POLL] master_oid=%s symbol=%s side=%s sl=%s tp=%s synced",
                            master_oid,
                            symbol,
                            open_side,
                            sl,
                            tp,
                        )

                await asyncio.sleep(1.0)

        poll_task = asyncio.create_task(_runner())

        def _cleanup(done: asyncio.Task) -> None:
            self._master_tpsl_poll_tasks.pop(master_oid, None)
            if done.cancelled():
                return
            try:
                exc = done.exception()
            except asyncio.CancelledError:
                return
            if exc:
                log.warning("[TPSL POLL] master_oid=%s err=%r", master_oid, exc)

        poll_task.add_done_callback(_cleanup)
        self._master_tpsl_poll_tasks[master_oid] = poll_task

    def _resolve_slave_side(self, master_oid: str, slave_name: str, fallback_side: int) -> int:
        slave_meta = (self.copier._slave_meta.get(master_oid) or {}).get(slave_name) or {}
        side_value = slave_meta.get("side")
        try:
            return int(side_value)
        except (TypeError, ValueError):
            return int(fallback_side)

    def _schedule_slave_deals_poll(self, master_oid: str, side_hint: int) -> None:
        if not self.slaves:
            return

        task = self._slave_poll_tasks.get(master_oid)
        if task and not task.done():
            return

        async def _runner() -> None:
            max_wait_sec = min(45.0, max(8.0, self._max_slave_delay_sec + 8.0))
            deadline = asyncio.get_running_loop().time() + max_wait_sec
            all_linked_rounds = 0

            while asyncio.get_running_loop().time() < deadline:
                mapping = self.copier.links.get(master_oid) or {}
                linked_count = 0

                for s in self.slaves:
                    soid = mapping.get(s.name)
                    if not soid:
                        continue
                    linked_count += 1
                    side_for_slave = self._resolve_slave_side(master_oid, s.name, side_hint)
                    await self._fetch_and_apply_deals(wallet=s, order_id=soid, side=side_for_slave)

                if linked_count == len(self.slaves):
                    all_linked_rounds += 1
                else:
                    all_linked_rounds = 0

                if all_linked_rounds >= 3:
                    return

                await asyncio.sleep(0.75)

        poll_task = asyncio.create_task(_runner())

        def _cleanup(done: asyncio.Task) -> None:
            self._slave_poll_tasks.pop(master_oid, None)
            if done.cancelled():
                return
            try:
                exc = done.exception()
            except asyncio.CancelledError:
                return
            if exc:
                log.warning("[PNL] slave deals poll failed master_oid=%s err=%r", master_oid, exc)

        poll_task.add_done_callback(_cleanup)
        self._slave_poll_tasks[master_oid] = poll_task

    async def _pnl_from_order_event(self, ev: OrderEvent) -> None:
        """
        PnL триггерим на рост dealVol:
          - дергаем REST get_order_deals по мастеру
          - и по слейвам (если уже знаем slave_order_id)
        """
        should_fetch = False
        if "dealVol" in ev.changes:
            old, new = ev.changes["dealVol"]
            old_f = _safe_float(old) or 0.0
            new_f = _safe_float(new) or 0.0
            should_fetch = new_f > old_f
        elif ev.type == "NEW":
            # Некоторые исполнения приходят сразу первым кадром (без UPDATE),
            # поэтому при NEW + dealVol>0 тоже поднимаем fills.
            should_fetch = (ev.snapshot.deal_vol or 0.0) > 0

        if not should_fetch:
            return

        # мастер fills
        await self._fetch_and_apply_deals(wallet=self.master, order_id=ev.snapshot.order_id, side=ev.snapshot.side)

        # слейвы fills (если уже связали orderId)
        master_oid = ev.snapshot.order_id
        mapping = self.copier.links.get(master_oid) or {}
        for s in self.slaves:
            soid = mapping.get(s.name)
            if soid:
                side_for_slave = self._resolve_slave_side(master_oid, s.name, ev.snapshot.side)
                await self._fetch_and_apply_deals(wallet=s, order_id=soid, side=side_for_slave)

        # Для delay_sec и гонок между copier/pnl делаем короткий polling слейв-сделок.
        self._schedule_slave_deals_poll(master_oid, ev.snapshot.side)

    async def _get_contract_size(self, symbol: str) -> float:
        """Кешируемый запрос contractSize для символа. Возвращает 1.0 если не найден."""
        if symbol not in self._contract_sizes:
            try:
                from . import order_v2
                detail = await asyncio.to_thread(order_v2.get_contract_detail, symbol, self.master.proxy)
                if detail and detail.get("contractSize"):
                    self._contract_sizes[symbol] = float(detail["contractSize"])
                else:
                    self._contract_sizes[symbol] = 1.0
            except Exception:
                self._contract_sizes[symbol] = 1.0
        return self._contract_sizes[symbol]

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
                symbol = str(resp.get("symbol") or resp.get("data", {}).get("symbol") or "")

            # qty из MEXC = число контрактов. PnL в USDT = (price_diff) × qty × contractSize.
            # Умножаем qty на contractSize один раз здесь, чтобы и fills, и PnL-ledger
            # работали с реальным объёмом базовой валюты (BTC), а не контрактами.
            cs = await self._get_contract_size(symbol)
            qty_base = float(qty) * cs

            fill = Fill(
                wallet=wallet,
                symbol=symbol,
                side=int(side),
                qty=qty_base,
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