"""
Auth router — OTP-авторизация через Redis Request-Reply.

POST /auth/otp/request  → запрос OTP-кода (отправляется в Telegram)
POST /auth/otp/verify   → проверка кода, получение access+refresh токенов
POST /auth/refresh      → обновление access token по refresh token
POST /auth/logout       → выход (отзыв всех refresh tokens)
POST /auth/login        → legacy endpoint (backward compat)
"""

import os

from fastapi import APIRouter, Depends, HTTPException, status

from src.backend.ingress.app.dependencies import get_current_user
from src.backend.ingress.app.models import (
    LoginRequest,
    LoginResponse,
    OtpRequestBody,
    OtpVerifyBody,
    RefreshTokenBody,
    TokenPairResponse,
)
from src.backend.ingress.app.services.reply_client import request_reply

router = APIRouter(prefix="/auth", tags=["auth"])

STREAM_AUTH = os.getenv("STREAM_AUTH", "{incoming}:auth")


@router.post("/otp/request", summary="Запросить OTP-код (отправляется в Telegram)")
async def otp_request(body: OtpRequestBody):
    result = await request_reply(
        STREAM_AUTH,
        {"action": "request_otp", "telegram_id": str(body.telegram_id)},
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    if "error" in result:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result["error"])
    return {"session_id": result["session_id"], "expires_in": result["expires_in"]}


@router.post("/otp/verify", response_model=TokenPairResponse, summary="Проверить OTP и получить токены")
async def otp_verify(body: OtpVerifyBody):
    result = await request_reply(
        STREAM_AUTH,
        {"action": "verify_otp", "telegram_id": str(body.telegram_id), "otp_code": body.otp_code},
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    if "error" in result:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result["error"])
    return TokenPairResponse(**result)


@router.post("/refresh", response_model=TokenPairResponse, summary="Обновить access token")
async def refresh_token(body: RefreshTokenBody):
    result = await request_reply(
        STREAM_AUTH,
        {"action": "refresh_token", "refresh_token": body.refresh_token},
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")

    error = result.get("error", "")
    if error in ("REFRESH_EXPIRED", "REFRESH_REVOKED"):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=error)
    if error == "SESSION_MISMATCH":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=error)
    if error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=error)

    return TokenPairResponse(**result)


@router.post("/logout", summary="Выход — отзыв всех refresh tokens")
async def logout(user_id: str = Depends(get_current_user)):
    result = await request_reply(
        STREAM_AUTH,
        {"action": "logout", "user_id": user_id},
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    return {"ok": True}


@router.post("/login", response_model=LoginResponse, summary="Legacy вход (без OTP)")
async def login(body: LoginRequest):
    result = await request_reply(
        STREAM_AUTH,
        {"action": "login", "telegram_id": str(body.telegram_id)},
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    if "error" in result:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result["error"])
    return LoginResponse(token=result["token"], user_id=result["user_id"])
