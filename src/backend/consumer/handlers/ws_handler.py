"""
WsHandler — обработчик событий из {incoming}:ws (TZ 4.2).

Сигналы (поле `signal` в WsSignalEvent):
  ping      → pong (no-op, логируем debug)
  action    → диспетчеризация действия по payload.action:
                stop_all_trades   → Trader.stop_all_trades()
                cancel_all_orders → Trader.cancel_all_orders()
  subscribe → логируем подписку (заглушка — расширить при реализации push-доставки)

Если для user_id нет активного Trader — предупреждение в лог, не ошибка
(пользователь мог не запустить торговлю).
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from ..handlers.http_handler import _decode_json
from .. import trader_client

log = logging.getLogger(__name__)


class WsHandler:
    def __init__(self) -> None:
        pass

    async def handle(self, data: Dict[str, Any]) -> None:
        """
        Точка входа: десериализация + маршрутизация по signal.
        `data` — плоский dict строк из Redis XREADGROUP.
        """
        signal        = data.get("signal", "")
        user_id       = data.get("user_id", "")
        connection_id = data.get("connection_id", "")
        payload       = _decode_json(data.get("payload", "{}"))

        log.info("ws_handler: user=%s signal=%s conn=%s", user_id, signal, connection_id)

        if signal == "ping":
            log.debug("ws_handler: pong user=%s conn=%s", user_id, connection_id)

        elif signal == "action":
            await self._handle_action(user_id, payload)

        elif signal == "subscribe":
            await self._handle_subscribe(user_id, payload)

        else:
            log.warning("ws_handler: неизвестный signal=%s user=%s", signal, user_id)

    # ---------------------------------------------------------------- signal handlers

    async def _handle_action(self, user_id: str, payload: dict) -> None:
        """
        Диспетчер действий пользователя через WS.
        payload: {action: "stop_all_trades" | "cancel_all_orders"}
        """
        action = payload.get("action", "")

        if action == "stop_all_trades":
            resp = await trader_client.stop_all_trades(user_id)
            log.info("ws_handler: stop_all_trades result user=%s %s", user_id, resp)

        elif action == "cancel_all_orders":
            resp = await trader_client.cancel_all_orders(user_id)
            log.info("ws_handler: cancel_all_orders result user=%s %s", user_id, resp)

        else:
            log.warning("ws_handler: неизвестное action=%s user=%s", action, user_id)

    async def _handle_subscribe(self, user_id: str, payload: dict) -> None:
        """
        Обработка подписки на тему (topic).
        Заглушка: логируем запрос.
        При реализации push-доставки здесь будет регистрация подписки в Redis.
        payload: {topic: "orders" | "fills" | "positions"}
        """
        topic = payload.get("topic", "")
        log.info("ws_handler: subscribe user=%s topic=%s (stored for future push)", user_id, topic)
