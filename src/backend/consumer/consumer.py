"""
Consumer — основной цикл чтения Redis Streams.

TZ 4.1 — Consumer Groups:
  - При старте создаём Consumer Group (XGROUP CREATE … mkstream=True, id='0')
  - Если группа уже существует (BUSYGROUP) — продолжаем без ошибки
  - Уникальное имя потребителя: consumer-{hostname}-{pid}
  - XREADGROUP BLOCK {BLOCK_MS} мс, COUNT {MAX_MESSAGES}

TZ 4.2 — Обработка сообщений:
  - Десериализация JSON-полей (payload, auth были сериализованы publisher.xadd)
  - Проверка идемпотентности: idempotent:{event_id} в Redis
  - Бизнес-логика: http_handler (маршрутизация по route) / ws_handler (по signal)
  - XACK после успешной обработки

TZ 4.3 — Retry / DLQ:
  - При ошибке хендлера: increment_retry(stream, msg_id)
  - Если retry_count >= MAX_RETRIES → send_to_dlq + XACK
  - Иначе: сообщение остаётся в PEL (Pending Entry List)
  - Фоновый Reaper (asyncio.Task): каждые PENDING_CHECK_SEC секунд
    запускает XPENDING + xclaim стагнирующих сообщений (idle > PENDING_MIN_IDLE_MS)
    и повторно вызывает _process()
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Optional

from .config import (
    BLOCK_MS,
    CONSUMER_GROUP,
    CONSUMER_NAME,
    MAX_MESSAGES,
    MAX_RETRIES,
    PENDING_CHECK_SEC,
    PENDING_MIN_IDLE_MS,
    STREAM_AUTH,
    STREAM_HTTP,
    STREAM_QUERY,
    STREAM_WS,
)
from .dlq import increment_retry, send_to_dlq
from .handlers.auth_handler import AuthHandler
from .handlers.http_handler import HttpHandler
from .handlers.query_handler import QueryHandler
from .handlers.ws_handler import WsHandler
from .idempotency import try_claim, release_claim
from .redis_client import get_client

log = logging.getLogger(__name__)

STREAMS = [STREAM_HTTP, STREAM_WS, STREAM_AUTH, STREAM_QUERY]


def _is_nogroup_error(exc: Exception) -> bool:
    return "NOGROUP" in str(exc)


class Consumer:
    def __init__(self) -> None:
        self.client = None
        self.http_handler: Optional[HttpHandler] = None
        self.ws_handler: Optional[WsHandler] = None
        self.auth_handler: Optional[AuthHandler] = None
        self.query_handler: Optional[QueryHandler] = None
        self._stop_event = asyncio.Event()
        # Защита от гонки reaper vs основной цикл: msg_id, которые сейчас в обработке
        self._in_flight: set[str] = set()

    # ------------------------------------------------------------------ start

    async def start(self) -> None:
        """Инициализирует Redis-клиент, хендлеры и consumer groups."""
        self.client = await get_client()
        self.http_handler  = HttpHandler()
        self.ws_handler    = WsHandler()
        self.auth_handler  = AuthHandler(self.client)
        self.query_handler = QueryHandler(self.client)
        await self._ensure_groups()
        log.info(
            "Consumer запущен: name=%s group=%s streams=%s",
            CONSUMER_NAME, CONSUMER_GROUP, STREAMS,
        )

    async def _ensure_groups(self) -> None:
        """
        TZ 4.1: Создаём Consumer Group для каждого стрима.
        id='0' → при первом старте группа будет читать с самого начала стрима.
        mkstream=True → стрим создаётся автоматически, если не существует.
        """
        for stream in STREAMS:
            try:
                await self.client.xgroup_create(stream, CONSUMER_GROUP, id="0", mkstream=True)
                log.info("Создана consumer group '%s' на стриме '%s'", CONSUMER_GROUP, stream)
            except Exception as exc:
                if "BUSYGROUP" in str(exc):
                    log.debug("Consumer group '%s' уже существует на '%s'", CONSUMER_GROUP, stream)
                else:
                    raise

    # ----------------------------------------------------------------- run

    async def run(self) -> None:
        """Точка запуска: инициализация + запуск фонового reaper + основной цикл."""
        await self.start()

        # TZ 4.3: фоновая задача для повторной обработки зависших сообщений
        asyncio.create_task(self._pending_reaper_loop())

        # '>' → доставлять только новые, ещё не доставленные сообщения
        stream_ids = {stream: ">" for stream in STREAMS}

        while not self._stop_event.is_set():
            try:
                results = await self.client.xreadgroup(
                    groupname=CONSUMER_GROUP,
                    consumername=CONSUMER_NAME,
                    streams=stream_ids,
                    count=MAX_MESSAGES,
                    block=BLOCK_MS,
                )
            except Exception as exc:
                if _is_nogroup_error(exc):
                    log.warning("XREADGROUP NOGROUP — пересоздаём consumer groups")
                    await self._ensure_groups()
                    await asyncio.sleep(0.5)
                    continue
                log.error("XREADGROUP error: %s — пауза 1 с", exc)
                await asyncio.sleep(1)
                continue

            if not results:
                continue  # timeout истёк, сообщений нет — повторяем

            for stream_name, messages in results:
                for msg_id, data in messages:
                    await self._process(stream_name, msg_id, data)

    async def stop(self) -> None:
        """Graceful shutdown: останавливает цикл."""
        self._stop_event.set()
        log.info("Consumer остановлен")

    # -------------------------------------------------------------- process

    async def _process(self, stream: str, msg_id: str, data: Dict[str, Any]) -> None:
        """
        TZ 4.2: Обработка одного сообщения.
          1. Защита от гонки reaper/main-loop через _in_flight
          2. Атомарный try_claim (SET NX) — идемпотентность
          3. Вызываем хендлер
          4. XACK
          5. При ошибке → release_claim + retry / DLQ
        """
        # ---- Защита от гонки: один msg_id — один обработчик ----
        if msg_id in self._in_flight:
            log.debug("In-flight msg_id=%s — пропускаем", msg_id)
            return
        self._in_flight.add(msg_id)  # нет await между проверкой и добавлением → атомарно

        event_id: str = data.get("event_id", "")

        # ---- TZ 4.2: Атомарная идемпотентность (SET NX) ----
        if event_id and not await try_claim(self.client, event_id):
            log.info("Дубликат event_id=%s — пропускаем (XACK)", event_id)
            await self.client.xack(stream, CONSUMER_GROUP, msg_id)
            self._in_flight.discard(msg_id)
            return

        try:
            if stream == STREAM_HTTP:
                await self.http_handler.handle(data)
            elif stream == STREAM_WS:
                await self.ws_handler.handle(data)
            elif stream == STREAM_AUTH:
                await self.auth_handler.handle(data)
            elif stream == STREAM_QUERY:
                await self.query_handler.handle(data)
            else:
                log.warning("_process: неизвестный стрим %s", stream)

            await self.client.xack(stream, CONSUMER_GROUP, msg_id)
            log.debug("XACK msg_id=%s stream=%s", msg_id, stream)

        except Exception as exc:
            log.error("Ошибка хендлера msg_id=%s stream=%s: %s", msg_id, stream, exc)
            # Снимаем резервирование — retry должен иметь возможность обработать
            if event_id:
                await release_claim(self.client, event_id)
            # Ошибки подключения к Redis/сети — не считаем как retry бизнес-логики
            exc_str = str(exc)
            is_conn_error = any(x in exc_str for x in ("Connect call failed", "Connection refused", "ClusterDown", "Error 111", "Error 110"))
            if is_conn_error:
                log.warning("Сетевая ошибка — не считаем retry для msg_id=%s", msg_id)
            else:
                await self._handle_failure(stream, msg_id, data, str(exc))

        finally:
            self._in_flight.discard(msg_id)

    async def _handle_failure(
        self,
        stream: str,
        msg_id: str,
        data: Dict[str, Any],
        error: str,
    ) -> None:
        """
        TZ 4.3: Retry-логика.
          - Счётчик retry хранится в Redis с TTL
          - Если достигнут MAX_RETRIES → сообщение идёт в DLQ + XACK
          - Иначе: остаётся в PEL, reaper заберёт его после PENDING_MIN_IDLE_MS
        """
        count = await increment_retry(self.client, stream, msg_id)
        log.warning(
            "Retry %d/%d msg_id=%s stream=%s",
            count, MAX_RETRIES, msg_id, stream,
        )

        if count >= MAX_RETRIES:
            await send_to_dlq(self.client, stream, msg_id, data, error)
            await self.client.xack(stream, CONSUMER_GROUP, msg_id)
            log.error("Отправлено в DLQ msg_id=%s stream=%s", msg_id, stream)

    # ------------------------------------------------------ pending reaper

    async def _pending_reaper_loop(self) -> None:
        """
        TZ 4.3: Фоновый цикл.
        Каждые PENDING_CHECK_SEC секунд проверяет PEL через XPENDING.
        Сообщения, зависшие дольше PENDING_MIN_IDLE_MS, забираем через XCLAIM
        и повторно обрабатываем (_process).
        """
        while not self._stop_event.is_set():
            await asyncio.sleep(PENDING_CHECK_SEC)
            for stream in STREAMS:
                try:
                    await self._claim_stale(stream)
                except Exception as exc:
                    if _is_nogroup_error(exc):
                        log.warning("Reaper NOGROUP — пересоздаём consumer groups")
                        await self._ensure_groups()
                        continue
                    log.error("Reaper error stream=%s: %s", stream, exc)

    async def _claim_stale(self, stream: str) -> None:
        """
        Запрашивает XPENDING с фильтром по idle-времени,
        затем XCLAIM захватывает найденные сообщения и повторно обрабатывает.
        """
        pending: List[Dict[str, Any]] = await self.client.xpending_range(
            stream,
            CONSUMER_GROUP,
            min="-",
            max="+",
            count=50,
            idle=PENDING_MIN_IDLE_MS,
        )
        if not pending:
            return

        for entry in pending:
            msg_id        = entry["message_id"]
            times_delivered = entry.get("times_delivered", 1)

            log.info(
                "Reaper: xclaim msg_id=%s stream=%s delivered=%d",
                msg_id, stream, times_delivered,
            )

            # Передаём ownership этому Consumer и получаем данные сообщения
            claimed = await self.client.xclaim(
                stream,
                CONSUMER_GROUP,
                CONSUMER_NAME,
                min_idle_time=PENDING_MIN_IDLE_MS,
                message_ids=[msg_id],
            )

            for claimed_id, claimed_data in claimed:
                await self._process(stream, claimed_id, claimed_data)
