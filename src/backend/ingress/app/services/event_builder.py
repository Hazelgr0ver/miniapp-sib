"""
EventBuilder — assembles a full event dict from a request payload.

Responsibilities:
  - Generate event_id  (UUID v4, idempotency key)
  - Generate trace_id  (UUID v4, distributed tracing)
  - Stamp current Unix timestamp
  - Choose target Redis stream name
  - Return a typed event model ready for XADD

Redis publishing is NOT done here — this service is stream-agnostic.
Actual XADD will be added in a publisher module when Redis is wired.
"""

import time
import uuid
from typing import Any, Dict

from src.backend.ingress.app.models import (
    AuthBlock,
    HttpEvent,
    HttpEventRequest,
    WsSignalEvent,
    WsSignalRequest,
)

# Хэш-тег {incoming} гарантирует что все ключи попадут в один слот кластера
STREAM_HTTP_INCOMING = "{incoming}:http"  # поток HTTP событий с фронта
STREAM_WS_INCOMING   = "{incoming}:ws"    # поток WS событий с фронта (MEXC пишет сюда напрямую)


def _new_id() -> str:
    # Генерирует уникальный UUID v4 — используется для event_id и trace_id
    return str(uuid.uuid4())


def _now_ts() -> int:
    # Текущее время в Unix секундах — метка времени события
    return int(time.time())


def build_http_event(
    request: HttpEventRequest,
    user_id: str,
    session_id: str,
    role: str = "user",
) -> tuple[HttpEvent, str]:
    """
    Собирает полное HttpEvent из запроса фронта.
    Добавляет: event_id, trace_id, auth блок, временную метку.
    Возвращает: (событие, имя потока куда его класть)
    """
    event = HttpEvent(
        event_id=_new_id(),          # уникальный ID для идемпотентности
        event_type=request.event_type,
        user_id=user_id,             # из JWT токена
        route=request.route,
        method=request.method,
        payload=request.payload,
        auth=AuthBlock(session_id=session_id, role=role),  # блок авторизации
        ts=_now_ts(),                # текущее время
        trace_id=_new_id(),          # отдельный ID для трассировки
    )
    return event, STREAM_HTTP_INCOMING


def build_ws_signal_event(
    request: WsSignalRequest,
    user_id: str,
) -> tuple[WsSignalEvent, str]:
    """
    Собирает полное WsSignalEvent из WS запроса фронта.
    MEXC listener не использует эту функцию — он пишет в Redis напрямую.
    """
    event = WsSignalEvent(
        event_id=_new_id(),
        event_type="ws_signal",
        user_id=user_id,
        connection_id=request.connection_id,
        signal=request.signal,
        payload=request.payload,
        ts=_now_ts(),
        trace_id=_new_id(),
    )
    return event, STREAM_WS_INCOMING

