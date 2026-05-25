"""
Pydantic schemas for Ingress events.

Based on contracts from TZ section 2.2.
"""

from typing import Any, Dict, Literal, Optional
from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Авторизация
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    telegram_id: int = Field(..., description="Telegram user_id (числовой)")


class RegisterRequest(BaseModel):
    telegram_id: int  = Field(..., description="Telegram user_id (числовой)")
    password:    str  = Field(..., min_length=6)


class LoginResponse(BaseModel):
    token:   str
    user_id: str  # UUID пользователя из таблицы users


# OTP flow

class OtpRequestBody(BaseModel):
    telegram_id: int = Field(..., ge=1, le=9_999_999_999, description="Telegram user_id")


class OtpVerifyBody(BaseModel):
    telegram_id: int = Field(..., ge=1, le=9_999_999_999, description="Telegram user_id")
    otp_code:    str = Field(..., min_length=6, max_length=6, description="6-значный код")


class RefreshTokenBody(BaseModel):
    refresh_token: str = Field(..., description="Refresh JWT")


class TokenPairResponse(BaseModel):
    access_token:  str
    refresh_token: str
    user_id:       str
    token_type:    str = "bearer"


# ---------------------------------------------------------------------------
# Блок авторизации внутри каждого события
# ---------------------------------------------------------------------------

class AuthBlock(BaseModel):
    # Вкладывается в каждое событие, чтобы consumer знал кто отправил
    session_id: str   # ID сессии пользователя
    role: str = "user"  # роль: user / admin


# ---------------------------------------------------------------------------
# HTTP событие с фронта  →  поток incoming:http
# ---------------------------------------------------------------------------

class HttpEventRequest(BaseModel):
    """
    То, что фронт присылает в теле запроса.
    Ingress дополнит это event_id, trace_id, ts и опубликует в Redis.
    """
    event_type: Literal["user_action"] = "user_action"  # тип события
    route: str = Field(..., description="Целевой endpoint, например /api/order/create")
    method: Literal["GET", "POST", "PUT", "DELETE", "PATCH"] = "POST"
    payload: Dict[str, Any] = Field(default_factory=dict)  # данные (настройки, аккаунты и т.д.)


class HttpEvent(BaseModel):
    """
    Полное событие, которое кладётся в поток incoming:http.
    Именно в таком виде Consumer будет его читать из Redis.
    """
    event_id: str          # UUID v4 — ключ идемпотентности (не обработать дважды)
    event_type: str        # "user_action"
    user_id: str           # кто отправил
    route: str             # куда направлено действие
    method: str            # HTTP метод
    payload: Dict[str, Any]  # данные действия
    auth: AuthBlock        # блок авторизации
    ts: int                # Unix timestamp в секундах
    trace_id: str          # UUID v4 — для трассировки запроса через всю систему


# ---------------------------------------------------------------------------
# WS событие с фронта через WebSocket  →  поток {incoming}:ws
# MEXC listener пишет в Redis напрямую, этот эндпоинт его не касается
# ---------------------------------------------------------------------------

class WsSignalRequest(BaseModel):
    """То, что фронт отправляет через WebSocket соединение."""
    signal: Literal["ping", "action", "subscribe"]  # тип WS сигнала
    connection_id: str   # ID WebSocket соединения пользователя
    payload: Dict[str, Any] = Field(default_factory=dict)  # данные действия


class WsSignalEvent(BaseModel):
    """
    Полное событие, которое кладётся в поток {incoming}:ws.
    Consumer читает его когда нужно обработать WS сигнал пользователя.
    """
    event_id: str
    event_type: Literal["ws_signal"] = "ws_signal"
    user_id: str
    connection_id: str   # ID WebSocket соединения
    signal: str          # ping / action / subscribe
    payload: Dict[str, Any]
    ts: int
    trace_id: str


# ---------------------------------------------------------------------------

class PublishAck(BaseModel):
    event_id: str   # ID сгенерированного события
    trace_id: str   # ID трассировки
    stream: str     # имя потока куда отправлено
    status: Literal["queued", "dry_run"] = "dry_run"
    # dry_run  — Redis ещё не подключён, событие только залогировано
    # queued   — событие успешно записано в Redis Stream (XADD)
