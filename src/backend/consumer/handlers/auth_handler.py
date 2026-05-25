"""
Auth handler — обрабатывает Request-Reply запросы из стрима {incoming}:auth.

Поддерживаемые action:
  request_otp   → генерирует OTP, отправляет в Telegram, возвращает { session_id, expires_in }
  verify_otp    → проверяет OTP, возвращает { access_token, refresh_token, user_id }
  refresh_token → ротирует refresh token, возвращает новую пару { access_token, refresh_token }
  logout        → отзывает все refresh tokens пользователя
  login         → legacy: вход без OTP (backward compat)
"""

from __future__ import annotations

import json
import logging
import os
import random
import string
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

import httpx
from jose import JWTError, jwt

from src.backend.db.repository import (
    create_otp_session,
    create_refresh_token,
    decrement_otp_attempts,
    delete_otp_session,
    get_active_otp_session,
    get_or_create_user,
    get_refresh_token_by_jti,
    get_user_by_id,
    invalidate_otp_sessions,
    revoke_all_user_tokens,
    revoke_refresh_token,
    write_auth_log,
)

log = logging.getLogger(__name__)

JWT_SECRET              = os.getenv("JWT_SECRET", "change-me-in-production")
JWT_ALGORITHM           = os.getenv("JWT_ALGORITHM", "HS256")
JWT_ACCESS_TTL_MINUTES  = int(os.getenv("JWT_ACCESS_TTL_MINUTES", "30"))
JWT_REFRESH_TTL_DAYS    = int(os.getenv("JWT_REFRESH_TTL_DAYS", "30"))

OTP_COOLDOWN_SECONDS    = int(os.getenv("OTP_COOLDOWN_SECONDS", "60"))
OTP_HOURLY_MAX          = int(os.getenv("OTP_HOURLY_MAX", "5"))
OTP_MAX_ATTEMPTS        = 5
OTP_TTL_SECONDS         = 300  # 5 минут

TELEGRAM_BOT_TOKEN      = os.getenv("TELEGRAM_BOT_TOKEN", "")
REPLY_TTL               = 30  # TTL ключа ответа в Redis


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _generate_otp() -> str:
    return "".join(random.choices(string.digits, k=6))


def _create_access_token(user: Dict[str, Any]) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=JWT_ACCESS_TTL_MINUTES)
    payload = {
        "user_id":      str(user["id"]),
        "sub":          str(user["id"]),  # backward compat
        "telegram_id":  str(user["telegram_id"]),
        "role":         user.get("role") or "user",
        "exp":          expire,
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def _create_refresh_token_jwt(user_id: str, session_id: str, jti: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(days=JWT_REFRESH_TTL_DAYS)
    payload = {
        "user_id":    user_id,
        "session_id": session_id,
        "jti":        jti,
        "exp":        expire,
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


async def _send_otp_via_telegram(telegram_id: int, otp: str) -> str | None:
    """Отправляет OTP. Возвращает None при успехе, строку с ошибкой при неудаче."""
    if not TELEGRAM_BOT_TOKEN:
        log.warning("TELEGRAM_BOT_TOKEN не задан — OTP не отправлен (dev-режим)")
        return None

    url  = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    text = (
        f"🔐 Ваш код входа: *{otp}*\n\n"
        f"Действителен 5 минут\\. Никому не сообщайте\\."
    )
    reply_markup = {
        "inline_keyboard": [[
            {"text": "🚀 Открыть приложение", "url": "https://t.me/MiniApp_Multi_account_bot/Sib"},
        ]]
    }
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(url, json={
                "chat_id":      telegram_id,
                "text":         text,
                "parse_mode":   "MarkdownV2",
                "reply_markup": reply_markup,
            })
        if resp.is_success:
            return None

        body = resp.json() if "application/json" in resp.headers.get("content-type", "") else {}
        desc = body.get("description", "").lower()
        log.warning("Telegram API %s: %s", resp.status_code, desc)

        if "chat not found" in desc or resp.status_code == 400:
            return "Telegram ID не найден. Убедитесь что ID указан верно."
        if resp.status_code == 403 or "blocked" in desc:
            return "Бот заблокирован. Разблокируйте бота и попробуйте снова."
        return "Не удалось отправить код. Попробуйте позже."

    except httpx.TimeoutException:
        log.error("Telegram API timeout telegram_id=%s", telegram_id)
        return "Сервис Telegram не отвечает. Попробуйте позже."
    except Exception as exc:
        log.error("Ошибка отправки OTP: %s", exc)
        return "Не удалось отправить код. Попробуйте позже."


async def _push_reply(client, correlation_id: str, payload: Dict[str, Any]) -> None:
    key = f"response:{{{correlation_id}}}"
    await client.lpush(key, json.dumps(payload))
    await client.expire(key, REPLY_TTL)


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------

class AuthHandler:
    def __init__(self, client) -> None:
        self.client = client  # Redis client

    async def handle(self, data: Dict[str, Any]) -> None:
        correlation_id = data.get("correlation_id", "")
        action         = data.get("action", "")

        if not correlation_id:
            log.warning("auth_handler: нет correlation_id, пропускаем")
            return

        try:
            if action == "request_otp":
                reply = await self._request_otp(data)
            elif action == "verify_otp":
                reply = await self._verify_otp(data)
            elif action == "refresh_token":
                reply = await self._refresh_token(data)
            elif action == "logout":
                reply = await self._logout(data)
            elif action == "login":
                reply = await self._legacy_login(data)
            elif action == "register":
                reply = {"error": "Регистрация через этот метод недоступна"}
            else:
                reply = {"error": f"Неизвестное действие: {action}"}
        except Exception as exc:
            log.exception("auth_handler: необработанная ошибка action=%s", action)
            reply = {"error": str(exc)}

        await _push_reply(self.client, correlation_id, reply)

    # ---------------------------------------------------------------- request_otp

    async def _request_otp(self, data: Dict[str, Any]) -> Dict[str, Any]:
        telegram_id = int(data["telegram_id"])

        user = await get_or_create_user(telegram_id)
        if user.get("status") == "blocked":
            await write_auth_log("otp_blocked", telegram_id=telegram_id, detail="blocked user")
            return {"error": "Аккаунт заблокирован"}

        # Rate limit: cooldown между кодами
        cooldown_key = f"otp:cooldown:{telegram_id}"
        ok = await self.client.set(cooldown_key, "1", ex=OTP_COOLDOWN_SECONDS, nx=True)
        if not ok:
            ttl = await self.client.ttl(cooldown_key)
            await write_auth_log("otp_blocked", telegram_id=telegram_id, detail=f"cooldown {ttl}s")
            return {"error": f"Код уже был отправлен. Повторите через {ttl} сек."}

        # Rate limit: не более OTP_HOURLY_MAX в час
        hourly_key = f"otp:hourly:{telegram_id}"
        count = await self.client.incr(hourly_key)
        if count == 1:
            await self.client.expire(hourly_key, 3600)
        if count > OTP_HOURLY_MAX:
            await write_auth_log("otp_blocked", telegram_id=telegram_id, detail="hourly limit")
            return {"error": "Превышен лимит кодов в час. Попробуйте позже."}

        # Инвалидируем старые OTP этого пользователя
        await invalidate_otp_sessions(telegram_id)

        # Генерируем новый OTP и сохраняем
        otp_code = _generate_otp()
        session = await create_otp_session(
            telegram_id=telegram_id,
            otp_code=otp_code,
            ttl_seconds=OTP_TTL_SECONDS,
            max_attempts=OTP_MAX_ATTEMPTS,
        )

        send_error = await _send_otp_via_telegram(telegram_id, otp_code)
        if send_error:
            # Откатываем: удаляем OTP-сессию и сбрасываем кулдаун
            await delete_otp_session(str(session["id"]))
            await self.client.delete(cooldown_key)
            # Уменьшаем почасовой счётчик обратно
            await self.client.decr(hourly_key)
            await write_auth_log("otp_failed", telegram_id=telegram_id, detail=send_error)
            return {"error": send_error}

        await write_auth_log("otp_requested", telegram_id=telegram_id, user_id=str(user["id"]))
        log.info("request_otp: код отправлен telegram_id=%s session_id=%s", telegram_id, session["session_id"])
        return {
            "session_id": str(session["session_id"]),
            "expires_in": OTP_TTL_SECONDS,
        }

    # ---------------------------------------------------------------- verify_otp

    async def _verify_otp(self, data: Dict[str, Any]) -> Dict[str, Any]:
        telegram_id = int(data["telegram_id"])
        otp_code    = str(data.get("otp_code", "")).strip()

        session = await get_active_otp_session(telegram_id)
        if not session:
            return {"error": "Нет активной OTP-сессии. Запросите новый код."}

        now        = datetime.now(timezone.utc)
        expires_at = session["expires_at"]
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)

        if now > expires_at:
            await delete_otp_session(str(session["id"]))
            await write_auth_log("otp_failed", telegram_id=telegram_id, detail="expired")
            return {"error": "Код истёк. Запросите новый."}

        if session["attempts_left"] <= 0:
            await delete_otp_session(str(session["id"]))
            await write_auth_log("otp_blocked", telegram_id=telegram_id, detail="no attempts left")
            return {"error": "Превышены попытки. Запросите новый код."}

        if session["otp_code"] != otp_code:
            remaining = await decrement_otp_attempts(str(session["id"]))
            await write_auth_log("otp_failed", telegram_id=telegram_id, detail=f"wrong code remaining={remaining}")
            log.warning("verify_otp: неверный код telegram_id=%s remaining=%s", telegram_id, remaining)
            if remaining <= 0:
                await delete_otp_session(str(session["id"]))
                return {"error": "Неверный код. Попытки исчерпаны. Запросите новый."}
            return {"error": f"Неверный код. Осталось попыток: {remaining}"}

        # Успех — удаляем OTP
        await delete_otp_session(str(session["id"]))

        user       = await get_or_create_user(telegram_id)
        user_id    = str(user["id"])
        session_id = str(uuid.uuid4())
        jti        = str(uuid.uuid4())

        access_token        = _create_access_token(user)
        refresh_token_str   = _create_refresh_token_jwt(user_id, session_id, jti)
        refresh_expires     = datetime.now(timezone.utc) + timedelta(days=JWT_REFRESH_TTL_DAYS)

        await create_refresh_token(
            user_id=user_id,
            session_id=session_id,
            jti=jti,
            expires_at=refresh_expires,
        )

        await write_auth_log("otp_success", telegram_id=telegram_id, user_id=user_id)
        log.info("verify_otp: успешный вход telegram_id=%s user_id=%s", telegram_id, user_id)

        return {
            "access_token":  access_token,
            "refresh_token": refresh_token_str,
            "user_id":       user_id,
            "token_type":    "bearer",
        }

    # ---------------------------------------------------------------- refresh_token

    async def _refresh_token(self, data: Dict[str, Any]) -> Dict[str, Any]:
        token_str = data.get("refresh_token", "")
        if not token_str:
            return {"error": "REFRESH_EXPIRED"}

        try:
            payload = jwt.decode(token_str, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        except JWTError:
            return {"error": "REFRESH_EXPIRED"}

        jti        = payload.get("jti")
        user_id    = payload.get("user_id")
        session_id = payload.get("session_id")

        if not all([jti, user_id, session_id]):
            return {"error": "SESSION_MISMATCH"}

        record = await get_refresh_token_by_jti(jti)
        if not record:
            return {"error": "REFRESH_REVOKED"}
        if record["revoked"]:
            return {"error": "REFRESH_REVOKED"}
        if str(record["user_id"]) != user_id:
            return {"error": "SESSION_MISMATCH"}
        if str(record["session_id"]) != session_id:
            return {"error": "SESSION_MISMATCH"}

        now        = datetime.now(timezone.utc)
        rec_exp    = record["expires_at"]
        if rec_exp.tzinfo is None:
            rec_exp = rec_exp.replace(tzinfo=timezone.utc)
        if now > rec_exp:
            return {"error": "REFRESH_EXPIRED"}

        # Ротация: отзываем старый, выдаём новый
        await revoke_refresh_token(jti)

        new_jti     = str(uuid.uuid4())
        new_exp     = datetime.now(timezone.utc) + timedelta(days=JWT_REFRESH_TTL_DAYS)
        await create_refresh_token(
            user_id=user_id,
            session_id=session_id,
            jti=new_jti,
            expires_at=new_exp,
        )

        user = await get_user_by_id(user_id)
        if not user:
            return {"error": "Пользователь не найден"}

        new_access  = _create_access_token(user)
        new_refresh = _create_refresh_token_jwt(user_id, session_id, new_jti)

        await write_auth_log("token_refreshed", user_id=user_id)
        log.info("refresh_token: ротация user_id=%s", user_id)

        return {
            "access_token":  new_access,
            "refresh_token": new_refresh,
            "user_id":       user_id,
            "token_type":    "bearer",
        }

    # ---------------------------------------------------------------- logout

    async def _logout(self, data: Dict[str, Any]) -> Dict[str, Any]:
        user_id = data.get("user_id", "")
        if not user_id:
            return {"error": "user_id не передан"}
        await revoke_all_user_tokens(user_id)
        await write_auth_log("logout", user_id=user_id)
        log.info("logout: user_id=%s", user_id)
        return {"ok": True}

    # ---------------------------------------------------------------- legacy login

    async def _legacy_login(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Обратная совместимость — вход без OTP (для внутренних нужд)."""
        telegram_id = int(data["telegram_id"])
        user = await get_or_create_user(telegram_id)
        if user.get("status") == "blocked":
            return {"error": "Аккаунт заблокирован"}
        token = _create_access_token(user)
        log.info("legacy_login: telegram_id=%s user_id=%s", telegram_id, user["id"])
        return {"token": token, "user_id": str(user["id"])}
