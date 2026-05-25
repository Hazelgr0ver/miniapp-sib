"""
HttpHandler — обработчик событий из {incoming}:http (TZ 4.2).

Маршрутизация по полю `route` HttpEvent:
  /api/trader/start   → запустить Trader (master + slaves)
  /api/trader/stop    → остановить Trader
  /api/order/place    → разместить ордер
  /api/order/cancel   → отменить ордера по IDs
  /api/order/tpsl     → изменить TP/SL на ордере

Все торговые операции делегируются trader-контейнеру через HTTP (trader_client).
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

from .. import trader_client

log = logging.getLogger(__name__)


def _decode_json(value: Any) -> dict:
    """Десериализует JSON-строку в dict; возвращает пустой dict при ошибке."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return {}
    return {}


class HttpHandler:
    def __init__(self) -> None:
        pass

    async def handle(self, data: Dict[str, Any]) -> None:
        """
        Точка входа: десериализация + маршрутизация.
        `data` — плоский dict строк из Redis XREADGROUP.
        """
        route   = data.get("route",   "")
        user_id = data.get("user_id", "")
        payload = _decode_json(data.get("payload", "{}"))

        log.info("http_handler: user=%s route=%s", user_id, route)

        if route == "/api/trader/start":
            await self._start_trader(user_id, payload)
        elif route == "/api/trader/stop":
            await self._stop_trader(user_id)
        elif route == "/api/order/place":
            await self._place_order(user_id, payload)
        elif route == "/api/order/cancel":
            await self._cancel_orders(user_id, payload)
        elif route == "/api/order/tpsl":
            await self._change_tpsl(user_id, payload)
        else:
            log.warning("http_handler: неизвестный маршрут route=%s user=%s", route, user_id)

    # ---------------------------------------------------------------- routes

    async def _start_trader(self, user_id: str, payload: dict) -> None:
        master_cfg: dict = payload.get("master", {})
        slaves_cfg: list = payload.get("slaves", [])
        resp = await trader_client.start_trader(user_id, master_cfg, slaves_cfg)
        log.info("start_trader result: user=%s %s", user_id, resp)

    async def _stop_trader(self, user_id: str) -> None:
        resp = await trader_client.stop_trader(user_id)
        log.info("stop_trader result: user=%s %s", user_id, resp)

    async def _place_order(self, user_id: str, payload: dict) -> None:
        resp = await trader_client.place_order(user_id, payload)
        log.info("place_order result: user=%s %s", user_id, resp)

    async def _cancel_orders(self, user_id: str, payload: dict) -> None:
        token:     str           = payload.get("token", "")
        order_ids: list          = payload.get("order_ids", [])
        proxy:     Optional[str] = payload.get("proxy")
        if order_ids:
            resp = await trader_client.cancel_orders(user_id, token, order_ids, proxy)
            log.info("cancel_orders result: user=%s %s", user_id, resp)

    async def _change_tpsl(self, user_id: str, payload: dict) -> None:
        token:    str             = payload.get("token", "")
        order_id: str             = payload.get("order_id", "")
        tp:       Optional[float] = payload.get("tp")
        sl:       Optional[float] = payload.get("sl")
        proxy:    Optional[str]   = payload.get("proxy")
        resp = await trader_client.change_tpsl(user_id, token, order_id, tp, sl, proxy)
        log.info("change_tpsl result: user=%s order=%s %s", user_id, order_id, resp)
