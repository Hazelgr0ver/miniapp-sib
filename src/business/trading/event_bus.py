from __future__ import annotations
import asyncio
import inspect
from typing import Any, Awaitable, Callable, Dict, List, Tuple

Handler = Callable[[Any], Any]  # может быть sync или async

class EventBus:
    """
    WS-цикл должен быть максимально легким: просто emit().
    Диспетчер отдельно раздает события обработчикам.
    """
    def __init__(self, max_queue: int = 10_000):
        self._subs: Dict[str, List[Handler]] = {}
        self._q: asyncio.Queue[Tuple[str, Any]] = asyncio.Queue(maxsize=max_queue)
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    def on(self, event_name: str, handler: Handler) -> None:
        self._subs.setdefault(event_name, []).append(handler)

    async def emit(self, event_name: str, payload: Any) -> None:
        await self._q.put((event_name, payload))

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except BaseException:
                # CancelledError — BaseException в Python 3.8+, Exception его не ловит
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._stop.is_set():
            event_name, payload = await self._q.get()
            handlers = self._subs.get(event_name, [])
            for h in handlers:
                try:
                    if inspect.iscoroutinefunction(h):
                        asyncio.create_task(h(payload))
                    else:
                        h(payload)
                except Exception:
                    # тут можно воткнуть логгер
                    pass