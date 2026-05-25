"""
Ingress service — фабрика FastAPI приложения.

Обязанности:
  - Принимать HTTP события от фронтенда
  - Проверять JWT токены (авторизация)
  - Ограничивать частоту запросов по user_id (rate limiting)
  - Собирать типизированные события (event_id, trace_id, timestamp)
  - Публиковать в Redis Streams (подключится позже через модуль publisher)
"""

import logging
import os

from dotenv import load_dotenv

# load_dotenv() вызываем ДО импорта роутеров — чтобы все os.getenv() в модулях
# получали значения из .env файла при инициализации
load_dotenv()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager

from src.backend.ingress.app.routers.auth import router as auth_router
from src.backend.ingress.app.routers.events import router as events_router
from src.backend.ingress.app.routers.trading import router as trading_router
from src.backend.ingress.app.routers.accounts import router as accounts_router
from src.backend.ingress.app.routers.stats import router as stats_router
from src.backend.ingress.app.routers.payments import router as payments_router
from src.backend.ingress.app.services.reply_client import close_async_client

# Настраиваем логирование — уровень берём из .env (по умолчанию INFO)
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        await close_async_client()

    # Создаём экземпляр FastAPI с описанием для OpenAPI документации
    app = FastAPI(
        title="Ingress API",
        description="Единая точка входа: валидация, авторизация, публикация событий в Redis Streams.",
        version="0.1.0",
        lifespan=lifespan,
    )

    # CORS — разрешаем запросы с адресов из переменной CORS_ORIGINS
    # По умолчанию только localhost (для продакшена задать настоящий домен)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=os.getenv("CORS_ORIGINS", "http://localhost").split(","),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Подключаем роутеры: авторизация (/auth/*), события (/api/events/*), торговые данные (/api/*)
    app.include_router(auth_router)
    app.include_router(events_router)
    app.include_router(trading_router)
    app.include_router(accounts_router)
    app.include_router(stats_router)
    app.include_router(payments_router)

    @app.get("/health", tags=["health"])
    def health():
        # Простая проверка — Docker/nginx используют этот endpoint для healthcheck
        return {"status": "ok"}

    return app


app = create_app()
