"""
Events router — ingress endpoints for frontend events.

POST /api/events/http  →  publish HttpEvent to incoming:http stream
POST /api/events/ws    →  publish WsSignalEvent to incoming:ws stream

Redis publishing is stubbed (status = "dry_run").
Replace publisher.publish() when Redis is wired.
"""

import logging

from fastapi import APIRouter, Depends, status

from src.backend.ingress.app.dependencies import get_current_user, get_session_id
from src.backend.ingress.app.middleware.rate_limiter import rate_limiter
from src.backend.ingress.app.models import (
    HttpEventRequest,
    PublishAck,
    WsSignalRequest,
)
from src.backend.ingress.app.services.event_builder import (
    build_http_event,
    build_ws_signal_event,
)
from src.backend.ingress.app.services import publisher

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/events", tags=["events"])


@router.post(
    "/http",
    response_model=PublishAck,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Принять HTTP событие с фронта",
)
def publish_http_event(
    body: HttpEventRequest,
    user_id: str         = Depends(get_current_user),  # JWT проверка → user_id
    session_id: str      = Depends(get_session_id),    # опциональный X-Session-Id
):
    """
    Принимает действие пользователя с фронта.
    Шаги:
    1. Проверить rate limit (не более 60 запросов/мин на пользователя)
    2. Собрать полное событие (event_id, trace_id, ts, auth блок)
    3. Опубликовать в Redis Stream {incoming}:http  ← TODO (сейчас dry_run)
    """
    # Шаг 1: проверяем не превышен ли лимит запросов для этого user_id
    rate_limiter.check(user_id)

    # Шаг 2: собираем полное событие — добавляем все служебные поля
    event, stream = build_http_event(
        request=body,
        user_id=user_id,
        session_id=session_id,
    )

    # Шаг 3: публикуем в Redis Stream
    # model_dump(mode='json') разворачивает вложенные объекты (AuthBlock и т.п.)
    entry_id = publisher.xadd(stream, event.model_dump(mode="json"))
    pub_status = "queued" if entry_id else "dry_run"

    if entry_id:
        log.info(
            "queued event_id=%s entry=%s stream=%s user=%s route=%s",
            event.event_id, entry_id, stream, user_id, event.route,
        )
    else:
        log.warning(
            "dry_run (Redis unavailable) event_id=%s stream=%s user=%s",
            event.event_id, stream, user_id,
        )

    # Возвращаем подтверждение фронту: event_id + trace_id для отладки
    return PublishAck(
        event_id=event.event_id,
        trace_id=event.trace_id,
        stream=stream,
        status=pub_status,
    )


@router.post(
    "/ws",
    response_model=PublishAck,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Принять WS событие с фронта",
)
def publish_ws_event(
    body: WsSignalRequest,
    user_id: str    = Depends(get_current_user),   # JWT проверка → user_id
    session_id: str = Depends(get_session_id),     # опциональный X-Session-Id
):
    """
    Принимает WS событие пользователя с фронта и публикует в {incoming}:ws.
    MEXC listener не использует этот эндпоинт — он пишет в Redis напрямую.
    """
    rate_limiter.check(user_id)

    event, stream = build_ws_signal_event(request=body, user_id=user_id)

    entry_id = publisher.xadd(stream, event.model_dump(mode="json"))
    pub_status = "queued" if entry_id else "dry_run"

    if entry_id:
        log.info(
            "queued event_id=%s entry=%s stream=%s user=%s signal=%s",
            event.event_id, entry_id, stream, user_id, event.signal,
        )
    else:
        log.warning(
            "dry_run (Redis unavailable) event_id=%s stream=%s user=%s",
            event.event_id, stream, user_id,
        )

    return PublishAck(
        event_id=event.event_id,
        trace_id=event.trace_id,
        stream=stream,
        status=pub_status,
    )
