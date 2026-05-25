from __future__ import annotations
import asyncio
import json
import logging
import os
from typing import Any, Dict, Optional

import websockets

log = logging.getLogger(__name__)

try:
    import orjson # type: ignore
except Exception:
    orjson = None

from .models import Wallet, OrderSnapshot, OrderEvent
from websockets.exceptions import ConnectionClosed

WS_URL = "wss://contract.mexc.com/edge"
MEXC_LOG_RAW_ORDER_SIGNAL = os.getenv("MEXC_LOG_RAW_ORDER_SIGNAL", "1").strip().lower() not in ("0", "false", "no")


def _raw_order_signal_view(data: Dict[str, Any]) -> Dict[str, Any]:
    keys = (
        "symbol", "orderId", "side", "orderType", "type", "state", "category",
        "vol", "dealVol", "price", "dealAvgPrice", "takeProfitPrice", "stopLossPrice",
        "createTime", "updateTime",
    )
    return {k: data.get(k) for k in keys if k in data}


def _raw_position_signal_view(data: Dict[str, Any]) -> Dict[str, Any]:
    keys = (
        "symbol", "positionType", "positionSide", "holdSide", "side",
        "holdVol", "vol", "positionVol",
        "takeProfitPrice", "takeProfit", "stopLossPrice", "stopLoss",
        "updateTime", "createTime",
    )
    return {k: data.get(k) for k in keys if k in data}


def _safe_float(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

def fast_loads(s: str) -> Dict[str, Any]:
    if orjson is not None:
        return orjson.loads(s)
    return json.loads(s)

def fast_dumps(o: Any) -> str:
    if orjson is not None:
        return orjson.dumps(o).decode("utf-8")
    return json.dumps(o, ensure_ascii=False)

def extract_changes(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, tuple]:
    keys = ("state", "dealVol", "price", "vol", "takeProfitPrice", "stopLossPrice")
    out: Dict[str, tuple] = {}
    for k in keys:
        if old.get(k) != new.get(k):
            out[k] = (old.get(k), new.get(k))
    return out

class MexcWsListener:
    """
    Слушает мастера по WS и генерирует OrderEvent.
    """
    def __init__(self, master: Wallet, on_event, on_position_update=None):
        self.master = master
        self.on_event = on_event  # async callback(OrderEvent)
        self.on_position_update = on_position_update  # async callback(dict)
        self._ws: Optional[websockets.WebSocketClientProtocol] = None
        self._stop = asyncio.Event()
        self._seen: Dict[str, Dict[str, Any]] = {}

    async def open(self) -> None:
        log.info("[WS] connecting to %s (master=%s)", WS_URL, self.master.name)
        self._stop.clear()
        self._ws = await websockets.connect(WS_URL, ping_interval=None, close_timeout=2)
        tok = (self.master.token or "").strip()
        log.info("[WS] connected, token prefix=%s len=%d", tok[:6], len(tok))
        await self._ws.send(fast_dumps({"method": "login", "param": {"token": tok}}))
        asyncio.create_task(self._ping_loop())
        log.info("[WS] login sent")

    async def close(self) -> None:
        self._stop.set()
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
        self._ws = None

    async def run(self) -> None:
        if not self._ws:
            await self.open()

        assert self._ws is not None
        ws = self._ws

        log.info("[WS] run loop started (master=%s)", self.master.name)

        while not self._stop.is_set():
            # --- безопасный recv ---
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=30.0)
            except asyncio.TimeoutError:
                log.debug("[WS] recv timeout 30s — no frames (master=%s)", self.master.name)
                continue
            except ConnectionClosed as e:
                log.warning("[WS] CLOSED master=%s code=%s reason=%s", self.master.name, e.code, e.reason)
                break
            except Exception as e:
                log.error("[WS] RECV ERROR master=%s: %r", self.master.name, e)
                break

            # --- парсинг JSON ---
            try:
                msg = fast_loads(raw)
            except Exception as e:
                head = raw[:200] if isinstance(raw, (bytes, str)) else repr(raw)[:200]
                log.warning("[WS] JSON PARSE ERROR: %r raw_head=%s", e, head)
                continue

            ch = msg.get("channel")

            # --- ответы rs.* (логин/ошибки/сервис) ---
            if isinstance(ch, str) and ch.startswith("rs."):
                log.info("[WS] SERVER msg master=%s: %s", self.master.name, msg)
                if ch == "rs.login":
                    # MEXC возвращает data: "success" (строка) при успехе
                    # или data: {"success": false, ...} при ошибке
                    data_field = msg.get("data")
                    if isinstance(data_field, dict):
                        ok = data_field.get("success", True)
                    else:
                        ok = (data_field == "success") if data_field is not None else True
                    if ok:
                        log.info("[WS] login OK master=%s — subscribing to order+position", self.master.name)
                        try:
                            await ws.send(
                                fast_dumps(
                                    {
                                        "method": "personal.filter",
                                        "param": {
                                            "filters": [
                                                {"filter": "order"},
                                                {"filter": "position"},
                                            ]
                                        },
                                    }
                                )
                            )
                            log.info("[WS] personal.filter sent (order+position subscription) master=%s", self.master.name)
                        except Exception as e:
                            log.error("[WS] send personal.filter error master=%s: %r", self.master.name, e)
                    else:
                        log.error("[WS] login FAILED master=%s msg=%s", self.master.name, msg)
                continue

            # --- если хочешь видеть все каналы, раскомментируй ---
            # if ch:
            #     print("[WS] channel:", ch)

            if ch == "push.personal.position":
                data = msg.get("data") or {}
                if not isinstance(data, dict):
                    continue

                if MEXC_LOG_RAW_ORDER_SIGNAL:
                    log.info(
                        "[WS] POSITION RAW master=%s channel=%s ts=%s payload=%s",
                        self.master.name,
                        ch,
                        msg.get("ts"),
                        _raw_position_signal_view(data),
                    )

                symbol = str(data.get("symbol") or data.get("contract") or "")
                side = data.get("positionType") or data.get("positionSide") or data.get("holdSide") or data.get("side")
                sl = _safe_float(data.get("stopLossPrice") or data.get("stopLoss"))
                tp = _safe_float(data.get("takeProfitPrice") or data.get("takeProfit"))

                if self.on_position_update and symbol:
                    try:
                        await self.on_position_update(
                            {
                                "symbol": symbol,
                                "side": side,
                                "stop_loss": sl,
                                "take_profit": tp,
                                "raw": data,
                            }
                        )
                    except Exception as e:
                        log.exception("[WS] on_position_update error master=%s: %r", self.master.name, e)
                continue

            if ch != "push.personal.order":
                continue

            data = msg.get("data") or {}
            if not isinstance(data, dict):
                continue

            oid = str(data.get("orderId") or "")
            if not oid:
                continue

            if MEXC_LOG_RAW_ORDER_SIGNAL:
                log.info(
                    "[WS] SIGNAL RAW master=%s channel=%s ts=%s oid=%s payload=%s",
                    self.master.name,
                    ch,
                    msg.get("ts"),
                    oid,
                    _raw_order_signal_view(data),
                )

            prev = self._seen.get(oid)
            ev_type = "NEW" if prev is None else "UPDATE"
            changes = extract_changes(prev, data) if prev else {}
            self._seen[oid] = data

            snap = OrderSnapshot(
                order_id=oid,
                symbol=str(data.get("symbol") or ""),
                side=int(data.get("side") or -1),
                order_type=int(data.get("orderType", data.get("type", 0)) or 0),
                vol=float(data.get("vol") or 0),
                deal_vol=float(data.get("dealVol") or 0),
                price=float(data["price"]) if data.get("price") is not None else None,
                deal_avg_price=float(data["dealAvgPrice"]) if data.get("dealAvgPrice") is not None else None,
                take_profit=float(data["takeProfitPrice"]) if data.get("takeProfitPrice") is not None else None,
                stop_loss=float(data["stopLossPrice"]) if data.get("stopLossPrice") is not None else None,
                state=int(data["state"]) if data.get("state") is not None else None,
                create_time_ms=int(data["createTime"]) if data.get("createTime") is not None else None,
                update_time_ms=int(data["updateTime"]) if data.get("updateTime") is not None else None,
                raw=data,
            )

            log.info("[WS] ORDER %s master=%s oid=%s symbol=%s side=%s state=%s",
                     ev_type, self.master.name, oid, snap.symbol, snap.side, snap.state)

            if MEXC_LOG_RAW_ORDER_SIGNAL:
                log.info(
                    "[WS] SIGNAL NORM master=%s oid=%s symbol=%s side=%s order_type=%s state=%s vol=%s deal_vol=%s price=%s deal_avg=%s tp=%s sl=%s changes=%s",
                    self.master.name,
                    oid,
                    snap.symbol,
                    snap.side,
                    snap.order_type,
                    snap.state,
                    snap.vol,
                    snap.deal_vol,
                    snap.price,
                    snap.deal_avg_price,
                    snap.take_profit,
                    snap.stop_loss,
                    changes,
                )

            try:
                await self.on_event(OrderEvent(type=ev_type, wallet=self.master, snapshot=snap, changes=changes))
            except Exception as e:
                log.exception("[WS] on_event error master=%s: %r", self.master.name, e)
    async def _ping_loop(self) -> None:
        while not self._stop.is_set():
            await asyncio.sleep(20)
            if self._ws:
                try:
                    await self._ws.send(fast_dumps({"method": "ping"}))
                except Exception:
                    pass