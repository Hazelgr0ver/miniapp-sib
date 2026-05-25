"""
Stats router — агрегированная статистика пользователя.

  GET /api/stats/pnl        — суммарный реализованный PnL + ROI%
  GET /api/stats/fills      — история сделок (fills)
  GET /api/stats/positions  — закрытые позиции
"""

import os
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, status

from fastapi import APIRouter, Depends, HTTPException, Query, status

from src.backend.ingress.app.dependencies import get_current_user
from src.backend.ingress.app.services.reply_client import request_reply

router = APIRouter(prefix="/api/stats", tags=["stats"])

STREAM_QUERY = os.getenv("STREAM_QUERY", "{incoming}:query")


async def _query(resource: str, user_id: str) -> Dict[str, Any]:
    result = await request_reply(STREAM_QUERY, {"resource": resource, "user_id": user_id})
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    if "error" in result:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result["error"])
    return result


@router.get("/pnl", response_model=Dict[str, Any])
async def get_pnl(user_id: str = Depends(get_current_user)):
    return await _query("pnl", user_id)


@router.get("/fills", response_model=Dict[str, Any])
async def get_fills(user_id: str = Depends(get_current_user)):
    return await _query("fills", user_id)


@router.get("/positions", response_model=Dict[str, Any])
async def get_positions(user_id: str = Depends(get_current_user)):
    return await _query("positions", user_id)


@router.get("/chart", response_model=Dict[str, Any])
async def get_chart(
    period: str = Query(default="week", regex="^(day|week|month|year)$"),
    user_id: str = Depends(get_current_user),
):
    result = await request_reply(
        STREAM_QUERY,
        {"resource": "chart", "user_id": user_id, "period": period},
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    if "error" in result:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result["error"])
    return result
