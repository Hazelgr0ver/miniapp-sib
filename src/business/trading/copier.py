from __future__ import annotations
import asyncio
import hashlib
import logging
import random
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from .models import Wallet, OrderEvent
from .mexc_rest import MexcRest

log = logging.getLogger(__name__)

class Copier:
    """
    Отвечает ТОЛЬКО за копирование: create / tpsl / cancel.
    Поддерживает: задержку, фиксированную сумму входа USDT, установку плеча, TP/SL в %.
    """
    def __init__(self, rest: MexcRest, slaves: list[Wallet]):
        self.rest = rest
        self.slaves = slaves

        # master_oid -> slave_name -> slave_order_id
        self.links: Dict[str, Dict[str, str]] = {}
        self._cancel_sent: Dict[str, Dict[str, bool]] = {}
        # master_oid -> slave_name -> meta (для пересчёта TP/SL при UPDATE)
        self._slave_meta: Dict[str, Dict[str, dict]] = {}
        # Последние TP/SL мастера по ордеру; нужны, когда UPDATE пришел раньше создания slave-ордера.
        self._pending_master_tpsl: Dict[str, Tuple[Optional[float], Optional[float]]] = {}
        # Локальный one-way трекер мастера (в контрактах): symbol -> qty
        self._master_long_contracts: Dict[str, float] = {}
        self._master_short_contracts: Dict[str, float] = {}
        # (slave_name, symbol) -> поддерживается ли отдельный set_leverage endpoint
        self._set_leverage_supported: Dict[Tuple[str, str], bool] = {}
        # Активные master open-ордера по (symbol, open_side=1/3),
        # нужны как fallback для runtime TP/SL, если биржа не шлёт ORDER UPDATE.
        self._active_master_open_oid: Dict[Tuple[str, int], str] = {}
        # master_oid -> (symbol, open_side=1/3) для быстрых lookup в polling.
        self._master_open_meta: Dict[str, Tuple[str, int]] = {}
        # master_oid -> цена входа мастера, нужна для точного copy TP/SL в процентах от входа.
        self._master_open_entry_price: Dict[str, float] = {}
        # (symbol, open_side=1/3) -> последнее известное плечо мастера.
        self._master_open_leverage: Dict[Tuple[str, int], int] = {}
        # master_oid -> (symbol, long_delta, short_delta) для отката при отмене ордера
        self._master_oid_pos_adj: Dict[str, Tuple[str, float, float]] = {}

    def _build_external_oid(self, master_oid: str, slave_name: str) -> str:
        """
        MEXC ограничивает external_oid длиной 32 символа.
        Делаем короткий детерминированный id:
            c_<last14(master_oid)>_<8-hex hash(slave_name)>
        """
        base = (master_oid or "")[-14:]
        suffix = hashlib.sha1((slave_name or "").encode("utf-8")).hexdigest()[:8]
        return f"c_{base}_{suffix}"[:32]

    @staticmethod
    def _extract_order_id(resp: Any) -> Optional[str]:
        if not isinstance(resp, dict):
            return None
        data = resp.get("data")
        if isinstance(data, dict) and data.get("orderId"):
            return str(data["orderId"])
        if isinstance(data, list) and data and isinstance(data[0], dict) and data[0].get("orderId"):
            return str(data[0]["orderId"])
        return None

    @staticmethod
    def _is_insufficient_balance(resp: Any) -> bool:
        if not isinstance(resp, dict):
            return False
        code = str(resp.get("code", ""))
        msg = str(resp.get("message", "")).lower()
        return code == "2005" or "insufficient" in msg

    @staticmethod
    def _is_order_price_error(resp: Any) -> bool:
        if not isinstance(resp, dict):
            return False
        code = str(resp.get("code", ""))
        msg = str(resp.get("message", "")).lower()
        return code == "2007" or "price error" in msg

    @staticmethod
    def _is_leverage_error(resp: Any) -> bool:
        if not isinstance(resp, dict):
            return False
        code = str(resp.get("code", ""))
        msg = str(resp.get("message", "")).lower()
        return code == "2006" or ("leverage" in msg and "multiplier" in msg)

    @staticmethod
    def _is_open_risk_control_block(resp: Any) -> bool:
        if not isinstance(resp, dict):
            return False
        code = str(resp.get("code", ""))
        msg = str(resp.get("message", "")).lower()
        return code == "6026" or "risk control verification" in msg

    @staticmethod
    def _is_set_leverage_unsupported(resp: Any) -> bool:
        if not isinstance(resp, dict):
            return False
        code = str(resp.get("code", ""))
        msg = str(resp.get("message", "")).lower()
        return code == "600" and "positionid" in msg and "symbol" in msg and "can't be null" in msg

    @staticmethod
    def _resolve_retry_leverage(slave: Wallet, resp: Any, preferred: Optional[int] = None) -> int:
        min_lev, max_lev = 1, 500
        if isinstance(resp, dict):
            ext = resp.get("_extend")
            if isinstance(ext, dict):
                try:
                    min_lev = int(ext.get("min") or min_lev)
                except (TypeError, ValueError):
                    min_lev = 1
                try:
                    max_lev = int(ext.get("max") or max_lev)
                except (TypeError, ValueError):
                    max_lev = 500
        if max_lev < min_lev:
            min_lev, max_lev = 1, 500

        try:
            preferred_val = int(float(preferred)) if preferred is not None else None
            if preferred_val is not None and preferred_val <= 0:
                preferred_val = None
        except (TypeError, ValueError):
            preferred_val = None

        try:
            slave_leverage = int(float(slave.leverage)) if slave.leverage is not None else None
            if slave_leverage is not None and slave_leverage <= 0:
                slave_leverage = None
        except (TypeError, ValueError):
            slave_leverage = None

        retry_lev = preferred_val if preferred_val is not None else (slave_leverage if slave_leverage is not None else 20)
        return max(min_lev, min(retry_lev, max_lev))

    @staticmethod
    def _parse_position_rows(resp: Any) -> List[Dict[str, Any]]:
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

    @staticmethod
    def _extract_leverage_from_payload(payload: Any) -> Optional[int]:
        if not isinstance(payload, dict):
            return None

        for key in ("leverage", "openLeverage", "positionLeverage", "holdLeverage", "marginLeverage"):
            try:
                lev = int(float(payload.get(key)))
            except (TypeError, ValueError):
                lev = None
            if lev is not None and lev > 0:
                return lev
        return None

    async def _resolve_master_open_leverage(
        self,
        master: Wallet,
        symbol: str,
        open_side: int,
        snap_raw: Optional[Dict[str, Any]] = None,
    ) -> Optional[int]:
        leverage = self._extract_leverage_from_payload(snap_raw)
        if leverage is not None:
            return leverage

        getter = getattr(self.rest, "get_open_positions", None)
        if getter is None:
            return None

        try:
            resp = await getter(master.token, symbol, master.proxy)
        except Exception as e:
            log.warning(
                "[COPIER] master leverage lookup failed master=%s symbol=%s side=%s err=%s",
                master.name,
                symbol,
                open_side,
                e,
            )
            return None

        rows = self._parse_position_rows(resp)
        fallback_leverage: Optional[int] = None
        for row in rows:
            sym = str(row.get("symbol") or row.get("contract") or "")
            if sym != symbol:
                continue

            lev = self._extract_leverage_from_payload(row)
            if lev is None:
                continue

            if fallback_leverage is None:
                fallback_leverage = lev

            qty_raw = (
                row.get("holdVol")
                or row.get("vol")
                or row.get("positionVol")
                or row.get("currentQty")
            )
            try:
                qty = float(qty_raw) if qty_raw is not None else None
            except (TypeError, ValueError):
                qty = None
            if qty is not None and qty <= 0:
                continue

            row_side = self._normalize_open_side(
                row.get("positionType")
                or row.get("positionSide")
                or row.get("holdSide")
                or row.get("side")
            )
            if row_side is None or row_side == int(open_side):
                return lev

        return fallback_leverage

    @staticmethod
    def _is_success(resp: Any) -> bool:
        return isinstance(resp, dict) and resp.get("success") is True

    @staticmethod
    def _normalize_tpsl_price(v: Optional[float]) -> Optional[float]:
        if v is None:
            return None
        try:
            value = float(v)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def _should_copy_master_tpsl(self, master_oid: str, slave: Wallet) -> bool:
        meta = (self._slave_meta.get(master_oid) or {}).get(slave.name) or {}
        mode = str(meta.get("mode") or getattr(slave, "mode", "") or "").strip().lower()
        if mode == "copy":
            return True
        if "copy_tp_sl_from_master" in meta:
            return bool(meta.get("copy_tp_sl_from_master"))

        has_custom_tpsl = slave.tp_percent is not None or slave.sl_percent is not None
        return bool(slave.copy_tp_sl_from_master or not has_custom_tpsl)

    @staticmethod
    def _resolve_slave_mode(slave: Wallet) -> str:
        mode = str(getattr(slave, "mode", "") or "").strip().lower()
        if mode in ("copy", "params"):
            return mode
        return "copy" if bool(slave.copy_tp_sl_from_master) else "params"

    @staticmethod
    def _resolve_slave_delay_sec(slave: Wallet) -> float:
        if bool(getattr(slave, "delay_enabled", False)):
            try:
                min_sec = max(0.0, float(getattr(slave, "delay_min_sec", 0.0) or 0.0))
            except (TypeError, ValueError):
                min_sec = 0.0
            try:
                max_sec = max(0.0, float(getattr(slave, "delay_max_sec", min_sec) or min_sec))
            except (TypeError, ValueError):
                max_sec = min_sec
            if max_sec < min_sec:
                min_sec, max_sec = max_sec, min_sec

            if max_sec <= 0.0:
                return 0.0
            if abs(max_sec - min_sec) < 1e-9:
                return max_sec
            return float(random.uniform(min_sec, max_sec))

        try:
            return max(0.0, float(slave.delay_sec or 0.0))
        except (TypeError, ValueError):
            return 0.0

    def _should_apply_runtime_master_tpsl(
        self,
        master_oid: str,
        slave: Wallet,
        sl_norm: Optional[float],
        tp_norm: Optional[float],
    ) -> bool:
        # В copy-режиме сохраняем старое поведение.
        if self._should_copy_master_tpsl(master_oid, slave):
            return True

        # В custom-режиме применяем явные runtime-уровни мастера (не None),
        # чтобы ручная правка SL/TP во время сделки синхронизировалась на слейв.
        return sl_norm is not None or tp_norm is not None

    def _resolve_slave_tpsl(
        self,
        master_oid: str,
        slave: Wallet,
        sl: Optional[float],
        tp: Optional[float],
    ) -> Tuple[Optional[float], Optional[float]]:
        sl_norm = self._normalize_tpsl_price(sl)
        tp_norm = self._normalize_tpsl_price(tp)

        # В copy-режиме применяем к слейву тот же процентный сдвиг от его цены входа,
        # чтобы TP/SL повторялись по % (а не как абсолютные цены мастера).
        if not self._should_copy_master_tpsl(master_oid, slave):
            return sl_norm, tp_norm

        master_entry = self._to_float(self._master_open_entry_price.get(master_oid))
        slave_meta = (self._slave_meta.get(master_oid) or {}).get(slave.name) or {}
        slave_entry = self._to_float(slave_meta.get("entry_price"))
        if master_entry is None or slave_entry is None:
            return sl_norm, tp_norm

        rebased_sl = slave_entry * (sl_norm / master_entry) if sl_norm is not None else None
        rebased_tp = slave_entry * (tp_norm / master_entry) if tp_norm is not None else None
        rebased_sl = self._normalize_tpsl_price(rebased_sl)
        rebased_tp = self._normalize_tpsl_price(rebased_tp)

        if rebased_sl != sl_norm or rebased_tp != tp_norm:
            log.info(
                "[COPIER] copy-mode tpsl rebase slave=%s master_oid=%s master_entry=%s slave_entry=%s sl=%s->%s tp=%s->%s",
                slave.name,
                master_oid,
                master_entry,
                slave_entry,
                sl_norm,
                rebased_sl,
                tp_norm,
                rebased_tp,
            )

        return rebased_sl, rebased_tp

    async def sync_runtime_tpsl_by_symbol(
        self,
        symbol: str,
        side_hint: Optional[int],
        sl: Optional[float],
        tp: Optional[float],
    ) -> None:
        sl_norm = self._normalize_tpsl_price(sl)
        tp_norm = self._normalize_tpsl_price(tp)

        candidate_oids: List[str] = []
        s = int(side_hint) if side_hint in (1, 2, 3, 4) else None

        if s in (1, 3):
            oid = self._active_master_open_oid.get((symbol, int(s)))
            if oid:
                candidate_oids.append(oid)
        elif s in (2, 4):
            open_side = 1 if s == 4 else 3
            oid = self._active_master_open_oid.get((symbol, open_side))
            if oid:
                candidate_oids.append(oid)
        else:
            for (sym, _open_side), oid in self._active_master_open_oid.items():
                if sym == symbol:
                    candidate_oids.append(oid)

        if not candidate_oids:
            log.info(
                "[COPIER] runtime tpsl no active mapping symbol=%s side=%s sl=%s tp=%s",
                symbol,
                side_hint,
                sl_norm,
                tp_norm,
            )
            return

        for master_oid in sorted(set(candidate_oids)):
            await self._sync_tpsl(master_oid, sl_norm, tp_norm)
            log.info(
                "[COPIER] runtime tpsl synced symbol=%s side=%s master_oid=%s sl=%s tp=%s",
                symbol,
                side_hint,
                master_oid,
                sl_norm,
                tp_norm,
            )

    def _normalize_master_side(self, symbol: str, side: int, qty_contracts: float) -> int:
        """
        Нормализует side для one-way поведения:
        - side=1 при открытом short трактуем как close short (2)
        - side=3 при открытом long  трактуем как close long  (4)
        И обновляет локальный трекер позиций мастера.
        """
        long_qty = float(self._master_long_contracts.get(symbol, 0.0) or 0.0)
        short_qty = float(self._master_short_contracts.get(symbol, 0.0) or 0.0)
        q = max(0.0, float(qty_contracts or 0.0))

        effective_side = int(side)
        if side == 1:
            if short_qty > 0:
                effective_side = 2
                short_qty = max(0.0, short_qty - q)
            else:
                effective_side = 1
                long_qty += q
        elif side == 3:
            if long_qty > 0:
                effective_side = 4
                long_qty = max(0.0, long_qty - q)
            else:
                effective_side = 3
                short_qty += q
        elif side == 2:
            short_qty = max(0.0, short_qty - q)
            effective_side = 2
        elif side == 4:
            long_qty = max(0.0, long_qty - q)
            effective_side = 4

        self._master_long_contracts[symbol] = long_qty
        self._master_short_contracts[symbol] = short_qty
        return effective_side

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

            # Заполненный ордер (state=3) — adj больше не нужен, чистим.
            if snap.state == 3:
                self._master_oid_pos_adj.pop(master_oid, None)

            # Если ордер отменён (state=4) без исполнения или частично —
            # откатываем изменение в счётчике позиций на незаполненный объём.
            if snap.state == 4:
                adj = self._master_oid_pos_adj.pop(master_oid, None)
                if adj:
                    sym, long_delta, short_delta = adj
                    filled = float(snap.deal_vol or 0)
                    total = float(snap.vol or 0)
                    unfilled_ratio = (total - filled) / total if total > 0 else 1.0
                    revert_long = long_delta * unfilled_ratio
                    revert_short = short_delta * unfilled_ratio
                    self._master_long_contracts[sym] = max(
                        0.0, self._master_long_contracts.get(sym, 0.0) - revert_long
                    )
                    self._master_short_contracts[sym] = max(
                        0.0, self._master_short_contracts.get(sym, 0.0) - revert_short
                    )

    def _resolve_entry_price(self, snap) -> Optional[float]:
        return snap.price or snap.deal_avg_price

    def _plan_copy_mode_order(
        self,
        snap,
        copy_side: int,
        base_vol: float,
        slave: Wallet,
        master_leverage: Optional[int] = None,
    ) -> tuple[Optional[float], int, Optional[float], Optional[float], Optional[int], bool]:
        entry_price = self._resolve_entry_price(snap)
        vol_scaled = max(1, int(base_vol * slave.qty_scale))
        tp_price = snap.take_profit
        sl_price = snap.stop_loss
        market_leverage: Optional[int] = None
        if copy_side in (1, 3):
            market_leverage = self._extract_leverage_from_payload({"leverage": master_leverage})
            if market_leverage is None and slave.leverage:
                market_leverage = int(slave.leverage)
        return entry_price, vol_scaled, tp_price, sl_price, market_leverage, True

    async def _plan_params_mode_order(
        self,
        snap,
        copy_side: int,
        base_vol: float,
        symbol: str,
        slave: Wallet,
    ) -> Optional[tuple[Optional[float], int, Optional[float], Optional[float], Optional[int], bool]]:
        entry_price = self._resolve_entry_price(snap)

        if copy_side in (1, 3) and slave.entry_amount_usdt is not None:
            if entry_price is None:
                log.warning(
                    "[COPIER] skip slave=%s symbol=%s reason=no entry price for entry_amount_usdt",
                    slave.name,
                    symbol,
                )
                return None
            vol_scaled = await self._calc_slave_volume(
                slave=slave,
                symbol=symbol,
                master_vol=base_vol,
                price=float(entry_price),
            )
        else:
            vol_scaled = max(1, int(base_vol * slave.qty_scale))

        tp_price: Optional[float] = None
        sl_price: Optional[float] = None
        has_custom_tpsl = slave.tp_percent is not None or slave.sl_percent is not None
        copy_master_tpsl = bool(slave.copy_tp_sl_from_master or not has_custom_tpsl)
        if copy_master_tpsl:
            tp_price = snap.take_profit
            sl_price = snap.stop_loss
        elif entry_price is not None and copy_side in (1, 3):
            sl_price, tp_price = self._calc_tpsl(
                side=copy_side,
                entry_price=float(entry_price),
                sl_pct=slave.sl_percent,
                tp_pct=slave.tp_percent,
                leverage=slave.leverage,
            )

        market_leverage: Optional[int] = None
        if copy_side in (1, 3) and slave.leverage:
            market_leverage = int(slave.leverage)

        return entry_price, vol_scaled, tp_price, sl_price, market_leverage, copy_master_tpsl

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
                leverage=slave.leverage,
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
        leverage: Optional[int] = None,
    ) -> Tuple[Optional[float], Optional[float]]:
        sl = None
        tp = None

        # В параметрическом режиме проценты TP/SL трактуем как целевой PnL %.
        # Для расчёта цены переводим в price move % через плечо: move% = target% / leverage.
        lev = None
        try:
            if leverage is not None:
                lev = float(leverage)
        except (TypeError, ValueError):
            lev = None

        eff_tp_pct = tp_pct
        eff_sl_pct = sl_pct
        if lev is not None and lev > 1.0:
            if eff_tp_pct is not None:
                eff_tp_pct = float(eff_tp_pct) / lev
            if eff_sl_pct is not None:
                eff_sl_pct = float(eff_sl_pct) / lev

        if side == 1:  # long open
            if eff_tp_pct is not None:
                tp = entry_price * (1.0 + eff_tp_pct / 100.0)
            if eff_sl_pct is not None:
                sl = entry_price * (1.0 - eff_sl_pct / 100.0)
        elif side == 3:  # short open
            if eff_tp_pct is not None:
                tp = entry_price * (1.0 - eff_tp_pct / 100.0)
            if eff_sl_pct is not None:
                sl = entry_price * (1.0 + eff_sl_pct / 100.0)
        return sl, tp

    @staticmethod
    def _to_float(v: Any) -> Optional[float]:
        try:
            out = float(v)
        except (TypeError, ValueError):
            return None
        return out if out > 0 else None

    @staticmethod
    def _parse_deals(resp: Any) -> List[Dict[str, Any]]:
        if not isinstance(resp, dict):
            return []

        data = resp.get("data")
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]

        if isinstance(data, dict):
            for k in ("records", "items", "deals", "dealDetails", "list"):
                v = data.get(k)
                if isinstance(v, list):
                    return [x for x in v if isinstance(x, dict)]

        for k in ("records", "items", "deals"):
            v = resp.get(k)
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]

        return []

    def _entry_price_from_status(self, resp: Any) -> Optional[float]:
        if not isinstance(resp, dict):
            return None

        data = resp.get("data")
        if isinstance(data, list) and data and isinstance(data[0], dict):
            data = data[0]

        if not isinstance(data, dict):
            return None

        for key in ("dealAvgPrice", "avgDealPrice", "dealPrice", "price"):
            p = self._to_float(data.get(key))
            if p is not None:
                return p
        return None

    def _entry_price_from_deals(self, resp: Any) -> Optional[float]:
        deals = self._parse_deals(resp)
        total_qty = 0.0
        total_notional = 0.0

        for d in deals:
            p = self._to_float(d.get("price") or d.get("dealPrice") or d.get("tradePrice"))
            q = self._to_float(d.get("vol") or d.get("qty") or d.get("volume") or d.get("dealVol"))
            if p is None or q is None:
                continue
            total_notional += p * q
            total_qty += q

        if total_qty <= 0:
            return None
        return total_notional / total_qty

    async def _resolve_slave_entry_price(
        self,
        slave: Wallet,
        slave_oid: str,
        fallback_price: Optional[float],
    ) -> Optional[float]:
        # После market create биржа может отдать fill не мгновенно.
        for attempt in range(5):
            try:
                status = await self.rest.get_order_status(slave.token, slave_oid, slave.proxy)
            except Exception:
                status = None
            p = self._entry_price_from_status(status)
            if p is not None:
                return p

            try:
                deals = await self.rest.get_order_deals(slave.token, slave_oid, slave.proxy)
            except Exception:
                deals = None
            p = self._entry_price_from_deals(deals)
            if p is not None:
                return p

            if attempt < 4:
                await asyncio.sleep(0.25)

        return fallback_price

    async def _copy_new_order(self, ev: OrderEvent) -> None:
        snap = ev.snapshot
        master_oid = snap.order_id

        self.links.setdefault(master_oid, {})
        self._cancel_sent.setdefault(master_oid, {})
        self._slave_meta.setdefault(master_oid, {})

        symbol = snap.symbol
        side = int(snap.side)
        otype = snap.order_type

        base_vol = float(snap.vol or 0)
        if base_vol <= 0:
            return

        long_before = self._master_long_contracts.get(symbol, 0.0)
        short_before = self._master_short_contracts.get(symbol, 0.0)
        copy_side = self._normalize_master_side(symbol, side, base_vol)
        long_after = self._master_long_contracts.get(symbol, 0.0)
        short_after = self._master_short_contracts.get(symbol, 0.0)
        self._master_oid_pos_adj[master_oid] = (
            symbol,
            long_after - long_before,
            short_after - short_before,
        )

        if copy_side in (1, 3):
            master_entry = self._to_float(self._resolve_entry_price(snap))
            if master_entry is not None:
                self._master_open_entry_price[master_oid] = master_entry

        side_map = {1: "LONG_OPEN", 3: "SHORT_OPEN", 2: "SHORT_CLOSE", 4: "LONG_CLOSE"}
        side_label = side_map.get(copy_side)
        if side_label is None:
            return

        master_open_leverage: Optional[int] = None
        if copy_side in (1, 3):
            cache_key = (symbol, int(copy_side))
            master_open_leverage = self._extract_leverage_from_payload(snap.raw)
            if master_open_leverage is None:
                master_open_leverage = self._master_open_leverage.get(cache_key)
            if master_open_leverage is None and any(self._resolve_slave_mode(s) == "copy" for s in self.slaves):
                master_open_leverage = await self._resolve_master_open_leverage(
                    master=ev.wallet,
                    symbol=symbol,
                    open_side=int(copy_side),
                    snap_raw=snap.raw,
                )
            if master_open_leverage is not None:
                self._master_open_leverage[cache_key] = int(master_open_leverage)

        for slave in self.slaves:
            ext_oid = self._build_external_oid(master_oid, slave.name)
            try:
                slave_mode = self._resolve_slave_mode(slave)

                # 1) задержка
                delay_sec = self._resolve_slave_delay_sec(slave)
                if delay_sec > 0:
                    if bool(getattr(slave, "delay_enabled", False)):
                        try:
                            min_delay_log = max(0.0, float(getattr(slave, "delay_min_sec", 0.0) or 0.0))
                        except (TypeError, ValueError):
                            min_delay_log = 0.0
                        try:
                            max_delay_log = max(0.0, float(getattr(slave, "delay_max_sec", 0.0) or 0.0))
                        except (TypeError, ValueError):
                            max_delay_log = min_delay_log
                        if max_delay_log < min_delay_log:
                            min_delay_log, max_delay_log = max_delay_log, min_delay_log
                        log.info(
                            "[COPIER] delay slave=%s mode=%s wait=%.2fs range=[%.2f, %.2f]",
                            slave.name,
                            slave_mode,
                            delay_sec,
                            min_delay_log,
                            max_delay_log,
                        )
                    else:
                        log.info(
                            "[COPIER] delay slave=%s mode=%s wait=%.2fs",
                            slave.name,
                            slave_mode,
                            delay_sec,
                        )
                    await asyncio.sleep(delay_sec)

                if slave_mode == "copy":
                    (
                        entry_price,
                        vol_scaled,
                        tp_price,
                        sl_price,
                        market_leverage,
                        copy_master_tpsl,
                    ) = self._plan_copy_mode_order(
                        snap=snap,
                        copy_side=copy_side,
                        base_vol=base_vol,
                        slave=slave,
                        master_leverage=master_open_leverage,
                    )
                else:
                    plan = await self._plan_params_mode_order(
                        snap=snap,
                        copy_side=copy_side,
                        base_vol=base_vol,
                        symbol=symbol,
                        slave=slave,
                    )
                    if plan is None:
                        continue
                    (
                        entry_price,
                        vol_scaled,
                        tp_price,
                        sl_price,
                        market_leverage,
                        copy_master_tpsl,
                    ) = plan

                # 4) применяем leverage
                # Для market-ордеров leverage передаём в create payload,
                # чтобы не добавлять лишнюю сетевую задержку отдельным set_leverage.
                if slave.leverage and copy_side in (1, 3) and otype == 1:
                    lev_key = (slave.name, symbol)
                    if self._set_leverage_supported.get(lev_key, True):
                        try:
                            lev_resp = await self.rest.set_leverage(
                                token=slave.token, symbol=symbol,
                                leverage=int(slave.leverage), proxy=slave.proxy,
                            )
                            if self._is_success(lev_resp):
                                self._set_leverage_supported[lev_key] = True
                            elif self._is_set_leverage_unsupported(lev_resp):
                                self._set_leverage_supported[lev_key] = False
                                log.info(
                                    "[COPIER] set_leverage disabled slave=%s symbol=%s (unsupported endpoint)",
                                    slave.name,
                                    symbol,
                                )
                            else:
                                log.warning(
                                    "[COPIER] set_leverage rejected slave=%s symbol=%s leverage=%s resp=%s",
                                    slave.name,
                                    symbol,
                                    slave.leverage,
                                    lev_resp,
                                )
                        except Exception as e:
                            log.warning("[COPIER] set_leverage failed slave=%s symbol=%s leverage=%s err=%s",
                                        slave.name, symbol, slave.leverage, e)

                log.info(
                    "[COPIER] mode=%s -> slave=%s symbol=%s side=%s(%s) raw_side=%s otype=%s state=%s deal_vol=%s vol=%s price=%s lev=%s entry_usdt=%s tp=%s sl=%s",
                    slave_mode,
                    slave.name,
                    symbol,
                    copy_side,
                    side_label,
                    side,
                    otype,
                    snap.state,
                    snap.deal_vol,
                    vol_scaled,
                    entry_price,
                    market_leverage if copy_side in (1, 3) else None,
                    slave.entry_amount_usdt if copy_side in (1, 3) else None,
                    tp_price,
                    sl_price,
                )

                async def _retry_price_error(
                    current_resp: Any,
                    base_oid: str,
                    leverage_override: Optional[int] = None,
                ) -> Any:
                    resp_local = current_resp
                    if not self._is_order_price_error(resp_local):
                        return resp_local

                    market_types = [2, 5] if otype == 1 else [5]
                    for idx, m_type in enumerate(market_types):
                        fallback_oid = f"{base_oid[:27]}m{m_type}{idx}"[:32]
                        log.warning(
                            "[COPIER] order price error, retry as market type=%s slave=%s symbol=%s side=%s vol=%s",
                            m_type,
                            slave.name,
                            symbol,
                            copy_side,
                            vol_scaled,
                        )
                        resp_retry = await self.rest.place_market(
                            token=slave.token,
                            symbol=symbol,
                            side_code=int(copy_side),
                            vol=vol_scaled,
                            external_oid=fallback_oid,
                            proxy=slave.proxy,
                            market_type=m_type,
                            leverage=leverage_override,
                        )
                        resp_local = resp_retry
                        if self._is_success(resp_retry) or not self._is_order_price_error(resp_retry):
                            break

                    return resp_local

                # 6) отправка ордера
                if otype == 1:
                    if entry_price is None:
                        log.warning("[COPIER] skip slave=%s symbol=%s reason=no price for limit order",
                                    slave.name, symbol)
                        continue
                    leverage = (
                        self._extract_leverage_from_payload({"leverage": market_leverage})
                        or self._extract_leverage_from_payload({"leverage": slave.leverage})
                        or 20
                    )
                    resp = await self.rest.place_limit_with_tpsl(
                        token=slave.token, symbol=symbol, side_open=side_label,
                        price=Decimal(str(entry_price)), vol=vol_scaled, leverage=leverage,
                        tp_price=Decimal(str(tp_price)) if tp_price is not None else None,
                        sl_price=Decimal(str(sl_price)) if sl_price is not None else None,
                        external_oid=ext_oid, price_protect=0, proxy=slave.proxy,
                    )
                else:
                    resp = await self.rest.place_market(
                        token=slave.token, symbol=symbol, side_code=int(copy_side),
                        vol=vol_scaled, external_oid=ext_oid, proxy=slave.proxy, market_type=2,
                        leverage=market_leverage,
                    )

                # Fallback на order price error (code=2007):
                # 1) Для LIMIT пробуем MARKET type=2.
                # 2) Если снова price error — пробуем MARKET type=5.
                # 3) Для MARKET(type=2) сразу пробуем type=5.
                resp = await _retry_price_error(resp, ext_oid, market_leverage)

                # Fallback на leverage error (code=2006):
                # endpoint set_leverage может быть недоступен для аккаунта,
                # поэтому повторяем create-ордер с leverage в payload.
                if copy_side in (1, 3) and self._is_leverage_error(resp):
                    preferred_retry_leverage = market_leverage
                    if preferred_retry_leverage is None and slave_mode == "copy":
                        preferred_retry_leverage = self._master_open_leverage.get((symbol, int(copy_side)))
                    if preferred_retry_leverage is None and slave_mode == "copy":
                        preferred_retry_leverage = await self._resolve_master_open_leverage(
                            master=ev.wallet,
                            symbol=symbol,
                            open_side=int(copy_side),
                            snap_raw=snap.raw,
                        )
                        if preferred_retry_leverage is not None:
                            self._master_open_leverage[(symbol, int(copy_side))] = int(preferred_retry_leverage)

                    retry_leverage = self._resolve_retry_leverage(
                        slave,
                        resp,
                        preferred=preferred_retry_leverage,
                    )
                    log.warning(
                        "[COPIER] leverage error, retry order with leverage=%s slave=%s symbol=%s side=%s",
                        retry_leverage,
                        slave.name,
                        symbol,
                        copy_side,
                    )
                    market_leverage = retry_leverage
                    retry_oid = f"{ext_oid[:28]}lv"[:32]
                    if otype == 1:
                        if entry_price is None:
                            log.warning(
                                "[COPIER] leverage-retry skipped slave=%s symbol=%s reason=no price for limit order",
                                slave.name,
                                symbol,
                            )
                        else:
                            resp = await self.rest.place_limit_with_tpsl(
                                token=slave.token,
                                symbol=symbol,
                                side_open=side_label,
                                price=Decimal(str(entry_price)),
                                vol=vol_scaled,
                                leverage=market_leverage,
                                tp_price=Decimal(str(tp_price)) if tp_price is not None else None,
                                sl_price=Decimal(str(sl_price)) if sl_price is not None else None,
                                external_oid=retry_oid,
                                price_protect=0,
                                proxy=slave.proxy,
                            )
                            resp = await _retry_price_error(resp, retry_oid, market_leverage)
                    else:
                        resp = await self.rest.place_market(
                            token=slave.token,
                            symbol=symbol,
                            side_code=int(copy_side),
                            vol=vol_scaled,
                            external_oid=retry_oid,
                            proxy=slave.proxy,
                            market_type=2,
                            leverage=market_leverage,
                        )
                        resp = await _retry_price_error(resp, retry_oid, market_leverage)

                # Fallback на risk-control reject (code=6026):
                # 1) для open в любом режиме пробуем убрать leverage,
                # 2) в params-режиме при fixed amount дополнительно пробуем master-sized объем.
                #
                # Используем market_type=5 на fallback-шагах и небольшой backoff,
                # чтобы не разгонять burst-запросы (code=510).
                if copy_side in (1, 3) and otype != 1 and self._is_open_risk_control_block(resp):
                    if market_leverage is not None:
                        no_lev_oid = f"{ext_oid[:28]}nl"[:32]
                        log.warning(
                            "[COPIER] risk-control open reject, retry without leverage slave=%s symbol=%s side=%s vol=%s mode=%s",
                            slave.name,
                            symbol,
                            copy_side,
                            vol_scaled,
                            slave_mode,
                        )
                        await asyncio.sleep(0.15)
                        resp = await self.rest.place_market(
                            token=slave.token,
                            symbol=symbol,
                            side_code=int(copy_side),
                            vol=vol_scaled,
                            external_oid=no_lev_oid,
                            proxy=slave.proxy,
                            market_type=5,
                            leverage=None,
                        )
                        market_leverage = None

                    # На части аккаунтов omission leverage в payload не сбрасывает
                    # фактическое плечо позиции. Пробуем явный leverage=1.
                    if self._is_open_risk_control_block(resp):
                        lev_key = (slave.name, symbol)
                        if self._set_leverage_supported.get(lev_key, True):
                            try:
                                lev_resp = await self.rest.set_leverage(
                                    token=slave.token,
                                    symbol=symbol,
                                    leverage=1,
                                    proxy=slave.proxy,
                                )
                                if self._is_success(lev_resp):
                                    self._set_leverage_supported[lev_key] = True
                                    log.info(
                                        "[COPIER] set_leverage(1) applied before risk-control retry slave=%s symbol=%s",
                                        slave.name,
                                        symbol,
                                    )
                                elif self._is_set_leverage_unsupported(lev_resp):
                                    self._set_leverage_supported[lev_key] = False
                                    log.info(
                                        "[COPIER] set_leverage disabled slave=%s symbol=%s (unsupported endpoint)",
                                        slave.name,
                                        symbol,
                                    )
                                else:
                                    log.warning(
                                        "[COPIER] set_leverage(1) rejected slave=%s symbol=%s resp=%s",
                                        slave.name,
                                        symbol,
                                        lev_resp,
                                    )
                            except Exception as e:
                                log.warning(
                                    "[COPIER] set_leverage(1) failed slave=%s symbol=%s err=%s",
                                    slave.name,
                                    symbol,
                                    e,
                                )

                        lev1_oid = f"{ext_oid[:28]}l1"[:32]
                        log.warning(
                            "[COPIER] risk-control still active, retry with leverage=1 slave=%s symbol=%s side=%s vol=%s mode=%s",
                            slave.name,
                            symbol,
                            copy_side,
                            vol_scaled,
                            slave_mode,
                        )
                        await asyncio.sleep(0.2)
                        resp = await self.rest.place_market(
                            token=slave.token,
                            symbol=symbol,
                            side_code=int(copy_side),
                            vol=vol_scaled,
                            external_oid=lev1_oid,
                            proxy=slave.proxy,
                            market_type=5,
                            leverage=1,
                        )
                        market_leverage = 1

                    base_vol_scaled = max(1, int(base_vol * slave.qty_scale))
                    if (
                        slave_mode == "params"
                        and self._is_open_risk_control_block(resp)
                        and base_vol_scaled != vol_scaled
                    ):
                        base_vol_oid = f"{ext_oid[:28]}bv"[:32]
                        log.warning(
                            "[COPIER] risk-control open reject, retry with master-sized vol slave=%s symbol=%s side=%s vol=%s",
                            slave.name,
                            symbol,
                            copy_side,
                            base_vol_scaled,
                        )
                        await asyncio.sleep(0.2)
                        resp = await self.rest.place_market(
                            token=slave.token,
                            symbol=symbol,
                            side_code=int(copy_side),
                            vol=base_vol_scaled,
                            external_oid=base_vol_oid,
                            proxy=slave.proxy,
                            market_type=5,
                            leverage=1,
                        )
                        vol_scaled = base_vol_scaled

                    if self._is_open_risk_control_block(resp):
                        log.error(
                            "[COPIER] open blocked by exchange risk-control after retries slave=%s symbol=%s side=%s mode=%s code=%s message=%s",
                            slave.name,
                            symbol,
                            copy_side,
                            slave_mode,
                            resp.get("code") if isinstance(resp, dict) else None,
                            resp.get("message") if isinstance(resp, dict) else str(resp),
                        )

                # Для insufficient не делаем дополнительный немедленный retry:
                # burst-запросы часто приводят к code=510 и скрывают первопричину.
                if copy_side in (1, 3) and self._is_insufficient_balance(resp):
                    log.warning(
                        "[COPIER] insufficient balance on open side=%s slave=%s symbol=%s vol=%s code=%s message=%s",
                        copy_side,
                        slave.name,
                        symbol,
                        vol_scaled,
                        resp.get("code") if isinstance(resp, dict) else None,
                        resp.get("message") if isinstance(resp, dict) else str(resp),
                    )

                # 7) достать orderId из ответа
                log.info("[COPIER] MEXC resp slave=%s: %s", slave.name, resp)
                slave_oid = self._extract_order_id(resp)

                if slave_oid:
                    effective_entry_price = float(entry_price) if entry_price is not None else None

                    # Для market+custom режима пересчитываем TP/SL от фактической цены входа слейва,
                    # иначе из-за слиппеджа/задержки процент цели может стать асимметричным.
                    tp_apply = tp_price
                    sl_apply = sl_price
                    if (
                        otype != 1
                        and copy_side in (1, 3)
                        and not copy_master_tpsl
                        and (slave.tp_percent is not None or slave.sl_percent is not None)
                    ):
                        resolved_entry = await self._resolve_slave_entry_price(
                            slave=slave,
                            slave_oid=slave_oid,
                            fallback_price=effective_entry_price,
                        )
                        if resolved_entry is not None:
                            effective_entry_price = float(resolved_entry)
                            sl_apply, tp_apply = self._calc_tpsl(
                                side=copy_side,
                                entry_price=effective_entry_price,
                                sl_pct=slave.sl_percent,
                                tp_pct=slave.tp_percent,
                                leverage=slave.leverage,
                            )
                            log.info(
                                "[COPIER] tpsl base slave=%s symbol=%s side=%s master_entry=%s slave_entry=%s tp=%s sl=%s",
                                slave.name,
                                symbol,
                                copy_side,
                                entry_price,
                                effective_entry_price,
                                tp_apply,
                                sl_apply,
                            )

                    self.links[master_oid][slave.name] = slave_oid
                    if copy_side in (1, 3):
                        self._active_master_open_oid[(symbol, int(copy_side))] = master_oid
                        self._master_open_meta[master_oid] = (symbol, int(copy_side))
                    elif copy_side in (2, 4):
                        open_side = 1 if int(copy_side) == 4 else 3
                        remaining_qty = (
                            self._master_long_contracts.get(symbol, 0.0) if open_side == 1
                            else self._master_short_contracts.get(symbol, 0.0)
                        )
                        if remaining_qty <= 0:
                            old_master_oid = self._active_master_open_oid.pop((symbol, open_side), None)
                            self._master_open_leverage.pop((symbol, open_side), None)
                            if old_master_oid:
                                self._master_open_meta.pop(old_master_oid, None)
                                self._master_open_entry_price.pop(old_master_oid, None)

                    self._slave_meta[master_oid][slave.name] = {
                        "mode": slave_mode,
                        "side": copy_side,
                        "entry_price": effective_entry_price,
                        "tp_percent": slave.tp_percent,
                        "sl_percent": slave.sl_percent,
                        "copy_tp_sl_from_master": copy_master_tpsl,
                    }
                    log.info("[COPIER] OK slave=%s slave_oid=%s", slave.name, slave_oid)
                    # Для market ордера TP/SL применяем отдельным запросом
                    if otype != 1 and (tp_apply is not None or sl_apply is not None):
                        apply_sl, apply_tp = self._resolve_slave_tpsl(
                            master_oid,
                            slave,
                            sl_apply,
                            tp_apply,
                        )
                        try:
                            tpsl_resp = await self.rest.change_tpsl(
                                slave.token, slave_oid, apply_sl, apply_tp, slave.proxy,
                            )
                            if not self._is_success(tpsl_resp):
                                log.warning(
                                    "[COPIER] post-market change_tpsl rejected slave=%s order_id=%s sl=%s tp=%s resp=%s",
                                    slave.name,
                                    slave_oid,
                                    apply_sl,
                                    apply_tp,
                                    tpsl_resp,
                                )
                        except Exception as e:
                            log.warning("[COPIER] post-market change_tpsl failed slave=%s order_id=%s err=%s",
                                        slave.name, slave_oid, e)

                    pending = self._pending_master_tpsl.get(master_oid)
                    if pending and self._should_apply_runtime_master_tpsl(
                        master_oid,
                        slave,
                        pending[0],
                        pending[1],
                    ):
                        pending_sl, pending_tp = pending
                        apply_sl, apply_tp = self._resolve_slave_tpsl(
                            master_oid,
                            slave,
                            pending_sl,
                            pending_tp,
                        )
                        try:
                            pending_resp = await self.rest.change_tpsl(
                                slave.token, slave_oid, apply_sl, apply_tp, slave.proxy,
                            )
                            if not self._is_success(pending_resp):
                                log.warning(
                                    "[COPIER] pending change_tpsl rejected slave=%s order_id=%s sl=%s tp=%s resp=%s",
                                    slave.name,
                                    slave_oid,
                                    apply_sl,
                                    apply_tp,
                                    pending_resp,
                                )
                        except Exception as e:
                            log.warning("[COPIER] pending change_tpsl failed slave=%s order_id=%s err=%s",
                                        slave.name, slave_oid, e)
                else:
                    log.warning("[COPIER] no orderId in response slave=%s resp=%s", slave.name, resp)

            except Exception as e:
                log.error("[COPIER] ERROR slave=%s symbol=%s side=%s vol_base=%s: %r",
                          slave.name, symbol, side, base_vol, e)

    async def _sync_tpsl(self, master_oid: str, sl: Optional[float], tp: Optional[float]) -> None:
        sl_norm = self._normalize_tpsl_price(sl)
        tp_norm = self._normalize_tpsl_price(tp)
        self._pending_master_tpsl[master_oid] = (sl_norm, tp_norm)

        mapping = self.links.get(master_oid) or {}
        for slave in self.slaves:
            if not self._should_apply_runtime_master_tpsl(master_oid, slave, sl_norm, tp_norm):
                continue
            slave_oid = mapping.get(slave.name)
            if not slave_oid:
                continue
            apply_sl, apply_tp = self._resolve_slave_tpsl(master_oid, slave, sl_norm, tp_norm)
            try:
                sync_resp = await self.rest.change_tpsl(slave.token, slave_oid, apply_sl, apply_tp, slave.proxy)
                if not self._is_success(sync_resp):
                    log.warning(
                        "[COPIER] sync change_tpsl rejected slave=%s order_id=%s sl=%s tp=%s resp=%s",
                        slave.name,
                        slave_oid,
                        apply_sl,
                        apply_tp,
                        sync_resp,
                    )
            except Exception as e:
                log.warning(
                    "[COPIER] sync change_tpsl failed slave=%s order_id=%s sl=%s tp=%s err=%s",
                    slave.name,
                    slave_oid,
                    apply_sl,
                    apply_tp,
                    e,
                )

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

