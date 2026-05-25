"""
FastAPI dependencies for Ingress.

get_current_user — validates JWT Bearer token, returns user_id.
"""

import os
from typing import Annotated

from fastapi import Depends, HTTPException, Header, status
from jose import JWTError, jwt

JWT_SECRET    = os.getenv("JWT_SECRET", "change-me-in-production")
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")


def _decode_token(token: str) -> str:
    """Расшифровывает JWT и возвращает user_id. При ошибке — HTTP 401."""
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        # Новый формат: user_id; старый: sub (backward compat)
        user_id: str | None = payload.get("user_id") or payload.get("sub")
        if not user_id:
            raise ValueError("в токене нет user_id")
        return user_id
    except (JWTError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Невалидный или просроченный токен: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        )


def get_current_user(
    authorization: Annotated[str | None, Header()] = None,
) -> str:
    """
    FastAPI dependency — подставляется в endpoint через Depends().
    Читает заголовок Authorization: Bearer <token>,
    проверяет подпись и возвращает user_id.
    Если токена нет или он невалидный — запрос не пройдёт дальше.
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Заголовок Authorization отсутствует или неверный формат",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # Вырезаем сам токен из строки "Bearer <token>"
    token = authorization.removeprefix("Bearer ").strip()
    return _decode_token(token)


def get_session_id(
    x_session_id: Annotated[str | None, Header(alias="X-Session-Id")] = None,
) -> str:
    """
    Читает необязательный заголовок X-Session-Id от фронта.
    Если не передан — возвращает пустую строку.
    Используется в auth-блоке каждого события.
    """
    return x_session_id or ""
