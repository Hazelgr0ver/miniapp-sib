from __future__ import annotations
import asyncio
import json
from typing import Any, Dict, Optional

import websockets

try:
    import orjson # type: ignore
except Exception:
    orjson = None

from .models import Wallet, OrderSnapshot, OrderEvent
from websockets.exceptions import ConnectionClosed

WS_URL = "wss://contract.mexc.com/edge"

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
    def __init__(self, master: Wallet, on_event):
        self.master = master
        self.on_event = on_event  # async callback(OrderEvent)
        self._ws: Optional[websockets.WebSocketClientProtocol] = None
        self._stop = asyncio.Event()
        self._seen: Dict[str, Dict[str, Any]] = {}

    async def open(self) -> None:
        print("[WS] connecting to", WS_URL)
        self._stop.clear()
        self._ws = await websockets.connect(WS_URL, ping_interval=None, close_timeout=2)
        tok = (self.master.token or "").strip()
        print("[WS] token fp:", tok[:6], "...", tok[-4:], "len=", len(tok))
        await self._ws.send(fast_dumps({"method": "login", "param": {"token": tok}}))
        await self._ws.send(fast_dumps({"method": "login", "param": {"token": self.master.token}}))
        asyncio.create_task(self._ping_loop())
        print("[WS] login sent")

    async def close(self) -> None:
        self._stop.set()
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
        self._ws = None

    import asyncio
    from websockets.exceptions import ConnectionClosed

    async def run(self) -> None:
        if not self._ws:
            await self.open()

        assert self._ws is not None
        ws = self._ws

        print("[WS] run loop started")

        while not self._stop.is_set():
            # --- безопасный recv ---
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=30.0)
            except asyncio.TimeoutError:
                print("[WS] recv timeout: no frames for 30s")
                continue
            except ConnectionClosed as e:
                print(f"[WS] CLOSED: code={e.code} reason={e.reason}")
                break
            except Exception as e:
                print("[WS] RECV ERROR:", repr(e))
                break

            # --- парсинг JSON ---
            try:
                msg = fast_loads(raw)
            except Exception as e:
                head = raw[:200] if isinstance(raw, (bytes, str)) else repr(raw)[:200]
                print("[WS] JSON PARSE ERROR:", repr(e), "raw_head=", head)
                continue

            ch = msg.get("channel")

            # --- ответы rs.* (логин/ошибки/сервис) ---
            if isinstance(ch, str) and ch.startswith("rs."):
                print("[WS] SERVER:", msg)
                if ch == "rs.login":
                    try:
                        await ws.send(
                            fast_dumps({"method": "personal.filter", "param": {"filters": [{"filter": "order"}]}})
                        )
                        print("[WS] personal.filter sent")
                    except Exception as e:
                        print("[WS] send personal.filter error:", repr(e))
                continue

            # --- если хочешь видеть все каналы, раскомментируй ---
            # if ch:
            #     print("[WS] channel:", ch)

            if ch != "push.personal.order":
                continue

            data = msg.get("data") or {}
            if not isinstance(data, dict):
                continue

            oid = str(data.get("orderId") or "")
            if not oid:
                continue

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

            print(f"[WS] ORDER {ev_type}: oid={oid} symbol={snap.symbol} side={snap.side} state={snap.state}")

            try:
                await self.on_event(OrderEvent(type=ev_type, wallet=self.master, snapshot=snap, changes=changes))
            except Exception as e:
                print("[WS] on_event error:", repr(e))
    async def _ping_loop(self) -> None:
        while not self._stop.is_set():
            await asyncio.sleep(20)
            if self._ws:
                try:
                    await self._ws.send(fast_dumps({"method": "ping"}))
                except Exception:
                    pass