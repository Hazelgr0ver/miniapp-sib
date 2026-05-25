"""
GET эндпоинты для чтения торговых данных.

Ingress НЕ обращается к БД напрямую.
Запросы уходят в Redis Stream {incoming}:query,
Consumer читает из PostgreSQL и возвращает результат через BLPOP.

  GET /api/orders     — список ордеров пользователя
  GET /api/fills      — список сделок
  GET /api/positions  — список закрытых позиций
"""

import os
import logging
import json
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from src.backend.ingress.app.dependencies import get_current_user
from src.backend.ingress.app.services.reply_client import request_reply

router = APIRouter(prefix="/api", tags=["trading-data"])
log = logging.getLogger(__name__)

STREAM_QUERY = os.getenv("STREAM_QUERY", "{incoming}:query")


class TradingSettingsPayload(BaseModel):
    current: Dict[str, str]
    defaults: Dict[str, str] | None = None


class TradingRunningPayload(BaseModel):
    enabled: bool
    source: str | None = None


class TradingCloseAllPayload(BaseModel):
    source: str | None = None


async def _query(user_id: str, resource: str) -> List[Dict[str, Any]]:
    result = await request_reply(
        STREAM_QUERY,
        {"resource": resource, "user_id": user_id},
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    return result.get("rows", [])


@router.get("/orders", response_model=List[Dict[str, Any]])
async def orders(user_id: str = Depends(get_current_user)):
    return await _query(user_id, "orders")


@router.get("/fills", response_model=List[Dict[str, Any]])
async def fills(user_id: str = Depends(get_current_user)):
    return await _query(user_id, "fills")


@router.get("/positions", response_model=List[Dict[str, Any]])
async def positions(user_id: str = Depends(get_current_user)):
    return await _query(user_id, "positions")


@router.get("/trading/settings", response_model=Dict[str, Dict[str, str]])
async def get_trading_settings(user_id: str = Depends(get_current_user)):
    result = await request_reply(
        STREAM_QUERY,
        {"resource": "trading_settings", "user_id": user_id},
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    if "error" in result:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result["error"])
    return result


@router.put("/trading/settings", response_model=Dict[str, Dict[str, str]])
async def update_trading_settings(body: TradingSettingsPayload, user_id: str = Depends(get_current_user)):
    payload = {
        "action": "save_trading_settings",
        "user_id": user_id,
        "current": json.dumps(body.current, ensure_ascii=False),
    }
    if body.defaults is not None:
        payload["defaults"] = json.dumps(body.defaults, ensure_ascii=False)

    result = await request_reply(
        STREAM_QUERY,
        payload,
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    if "error" in result:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result["error"])
    return result


@router.get("/trading/running", response_model=Dict[str, Any])
async def get_trading_running(user_id: str = Depends(get_current_user)):
    result = await request_reply(
        STREAM_QUERY,
        {
            "action": "get_trading_running",
            "user_id": user_id,
        },
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    if "error" in result:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result["error"])
    return result


@router.post("/trading/running", response_model=Dict[str, Any])
async def set_trading_running(body: TradingRunningPayload, user_id: str = Depends(get_current_user)):
    source = (body.source or "unknown").strip() or "unknown"
    log.info("trading running toggle request: user=%s enabled=%s source=%s", user_id, body.enabled, source)
    result = await request_reply(
        STREAM_QUERY,
        {
            "action": "set_trading_running",
            "user_id": user_id,
            "enabled": "1" if body.enabled else "0",
            "source": source,
        },
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    if "error" in result:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result["error"])
    return result


@router.post("/trading/close-all", response_model=Dict[str, Any])
async def close_all_positions(
    body: TradingCloseAllPayload | None = None,
    user_id: str = Depends(get_current_user),
):
    source = ((body.source if body else None) or "button").strip() or "button"
    log.info("trading close-all request: user=%s source=%s", user_id, source)
    result = await request_reply(
        STREAM_QUERY,
        {
            "action": "close_all_positions",
            "user_id": user_id,
            "source": source,
        },
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    if "error" in result:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result["error"])
    return result

