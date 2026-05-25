"""
Accounts router — CRUD для slave-аккаунтов пользователя.

Ingress НЕ обращается к БД напрямую.
Запросы идут через Redis Stream {incoming}:query → Consumer → PostgreSQL.

  GET  /api/accounts        — список аккаунтов текущего пользователя
  POST /api/accounts        — добавить аккаунт (uid + account_type + proxy)
"""

import os
from typing import Any, Dict, List, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from src.backend.ingress.app.dependencies import get_current_user
from src.backend.ingress.app.services.reply_client import request_reply
from src.backend.ingress.app.services.payment_store import get_active_subscription

router = APIRouter(prefix="/api/accounts", tags=["accounts"])

STREAM_QUERY = os.getenv("STREAM_QUERY", "{incoming}:query")


class AccountCreate(BaseModel):
    uid:          str                        = Field(..., description="MEXC UID аккаунта")
    account_type: Literal['master', 'slave'] = Field('slave', description="Тип аккаунта")
    proxy:        str                        = Field('', description="Прокси (protocol://user:pass@host:port)")
    token:        str                        = Field('', description="MEXC WEB-токен (WEBxxx...)")


class AccountUpdate(AccountCreate):
    pass


async def _fetch_user_accounts(user_id: str) -> List[Dict[str, Any]]:
    result = await request_reply(
        STREAM_QUERY,
        {"resource": "accounts", "user_id": user_id},
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    if "error" in result:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result["error"])
    rows = result.get("rows", [])
    return rows if isinstance(rows, list) else []


def _count_slave_accounts(rows: List[Dict[str, Any]]) -> int:
    return sum(1 for row in rows if str(row.get("account_type", "")).lower() == "slave")


def _validate_slave_subscription_limits(
    user_id: str,
    current_slave_count: int,
) -> None:
    subscription = get_active_subscription(user_id)
    if not subscription or not bool(subscription.get("active", False)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Для добавления слейв-аккаунтов нужна активная подписка",
        )

    accounts_limit = int(subscription.get("accounts_limit") or 0)
    if current_slave_count >= accounts_limit:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Достигнут лимит слейв-аккаунтов по подписке: {accounts_limit}",
        )


@router.get("", response_model=List[Dict[str, Any]])
async def list_accounts(user_id: str = Depends(get_current_user)):
    return await _fetch_user_accounts(user_id)


@router.post("", status_code=status.HTTP_201_CREATED, response_model=Dict[str, Any])
async def create_account(body: AccountCreate, user_id: str = Depends(get_current_user)):
    if body.account_type == "slave":
        rows = await _fetch_user_accounts(user_id)
        _validate_slave_subscription_limits(user_id, _count_slave_accounts(rows))

    result = await request_reply(
        STREAM_QUERY,
        {
            "action":       "create_account",
            "user_id":      user_id,
            "uid":          body.uid,
            "account_type": body.account_type,
            "proxy":        body.proxy,
            "token":        body.token,
        },
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    if "error" in result:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result["error"])
    return result.get("account", {})


@router.put("/{account_id}", response_model=Dict[str, Any])
async def update_account(account_id: str, body: AccountUpdate, user_id: str = Depends(get_current_user)):
    rows = await _fetch_user_accounts(user_id)
    existing_account = next(
        (row for row in rows if str(row.get("id", "")) == str(account_id)),
        None,
    )

    switching_to_slave = body.account_type == "slave" and (
        existing_account is None or str(existing_account.get("account_type", "")).lower() != "slave"
    )
    if switching_to_slave:
        _validate_slave_subscription_limits(user_id, _count_slave_accounts(rows))

    result = await request_reply(
        STREAM_QUERY,
        {
            "action":       "update_account",
            "user_id":      user_id,
            "account_id":   account_id,
            "uid":          body.uid,
            "account_type": body.account_type,
            "proxy":        body.proxy,
            "token":        body.token,
        },
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    if "error" in result:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=result["error"])
    return result.get("account", {})


@router.delete("/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(account_id: str, user_id: str = Depends(get_current_user)):
    result = await request_reply(
        STREAM_QUERY,
        {
            "action":     "delete_account",
            "user_id":    user_id,
            "account_id": account_id,
        },
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Consumer не ответил")
    if "error" in result:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=result["error"])
