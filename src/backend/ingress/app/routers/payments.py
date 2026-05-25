import hashlib
import base64
import json
import os
import uuid
from decimal import Decimal
from typing import Any, Dict, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from src.backend.ingress.app.dependencies import get_current_user
from src.backend.ingress.app.services.payment_store import (
    get_active_subscription,
    get_invoice,
    get_latest_invoice_for_user,
    save_invoice,
    update_from_webhook,
)

router = APIRouter(prefix="/api/payments", tags=["payments"])

HELEKET_API_URL    = os.getenv("HELEKET_API_URL", "https://api.heleket.com/v1/payment")
HELEKET_MERCHANT_ID = os.getenv("HELEKET_MERCHANT_ID", "")
HELEKET_API_KEY    = os.getenv("HELEKET_API_KEY", "")
HELEKET_CURRENCY   = os.getenv("HELEKET_CURRENCY", "USD")
HELEKET_SUCCESS_URL = os.getenv("HELEKET_SUCCESS_URL", "")
HELEKET_FAIL_URL   = os.getenv("HELEKET_FAIL_URL", "")
HELEKET_CALLBACK_URL = os.getenv("HELEKET_CALLBACK_URL", "")

PLAN_CONFIG: Dict[int, Dict[str, str]] = {
    1: {"amount": "90",  "label": "5 аккаунтов"},
    2: {"amount": "160", "label": "10 аккаунтов"},
    3: {"amount": "200", "label": "15 аккаунтов"},
    4: {"amount": "300", "label": "25 аккаунтов"},
    5: {"amount": "18",  "label": "+ доп. акк"},
    6: {"amount": "11",  "label": "50+ аккаунтов"},
    7: {"amount": "10",  "label": "100+ аккаунтов"},
}


class CreateInvoiceRequest(BaseModel):
    plan_id: int = Field(..., ge=1)
    amount: Optional[str] = None
    accounts_count: Optional[int] = Field(None, ge=1, le=250)


def _heleket_sign(data: dict) -> str:
    json_str = json.dumps(data, separators=(',', ':'), ensure_ascii=False)
    b64 = base64.b64encode(json_str.encode()).decode()
    return hashlib.md5((b64 + HELEKET_API_KEY).encode()).hexdigest()


def _heleket_verify_sign(payload: dict) -> bool:
    received = payload.get("sign", "")
    data = {k: v for k, v in payload.items() if k != "sign"}
    return received == _heleket_sign(data)


def _append_query_params(url: str, params: Dict[str, str]) -> str:
    if not url:
        return url
    parsed = urlsplit(url)
    existing = dict(parse_qsl(parsed.query, keep_blank_values=True))
    for key, value in params.items():
        if value:
            existing[key] = value
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(existing), parsed.fragment))


@router.post("/invoice", response_model=Dict[str, str])
async def create_invoice(body: CreateInvoiceRequest, user_id: str = Depends(get_current_user)):
    if not HELEKET_MERCHANT_ID:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="HELEKET_MERCHANT_ID не настроен")
    if not HELEKET_API_KEY:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="HELEKET_API_KEY не настроен")

    plan = PLAN_CONFIG.get(body.plan_id)
    if not plan:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Неизвестный тариф")

    order_id = f"{user_id}_{body.plan_id}_{uuid.uuid4().hex[:10]}"
    invoice_amount = str(Decimal(body.amount)) if body.amount else plan["amount"]

    payload: Dict[str, Any] = {
        "amount":   invoice_amount,
        "currency": HELEKET_CURRENCY,
        "order_id": order_id,
    }
    if HELEKET_SUCCESS_URL:
        payload["url_success"] = _append_query_params(HELEKET_SUCCESS_URL, {"order_id": order_id})
    if HELEKET_FAIL_URL:
        payload["url_return"] = _append_query_params(HELEKET_FAIL_URL, {"order_id": order_id})
    if HELEKET_CALLBACK_URL:
        payload["url_callback"] = HELEKET_CALLBACK_URL

    headers = {
        "merchant":     HELEKET_MERCHANT_ID,
        "sign":         _heleket_sign(payload),
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(HELEKET_API_URL, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Ошибка запроса к Heleket: {exc}")

    if response.status_code >= 400:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Heleket вернул {response.status_code}: {response.text}")

    response_data = response.json()
    result = response_data.get("result", {})
    payment_url = result.get("url")
    if not payment_url:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Не удалось получить ссылку оплаты из ответа Heleket: {response_data}")

    PLAN_LIMITS = {1: 5, 2: 10, 3: 15, 4: 25, 5: 50, 6: 100, 7: 250}
    accounts_limit = body.accounts_count or PLAN_LIMITS.get(body.plan_id, 0)

    try:
        save_invoice(
            order_id=order_id,
            user_id=user_id,
            plan_id=body.plan_id,
            amount=invoice_amount,
            currency=HELEKET_CURRENCY,
            payment_url=payment_url,
            status="created",
            provider_payload=response_data if isinstance(response_data, dict) else {"raw": str(response_data)},
            accounts_limit=accounts_limit,
        )
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Не удалось сохранить invoice: {exc}")

    return {"payment_url": payment_url, "order_id": order_id}


@router.get("/subscription/status", response_model=Dict[str, Any])
async def get_subscription_status(user_id: str = Depends(get_current_user)):
    sub = get_active_subscription(user_id)
    if sub is None:
        return {"active": False, "accounts_limit": 0, "expires_at": None, "days_left": 0}
    return sub


@router.post("/webhook", response_model=Dict[str, str])
async def heleket_webhook(request: Request):
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Невалидный JSON")

    if HELEKET_API_KEY and not _heleket_verify_sign(payload):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Неверная подпись webhook")

    order_id = payload.get("order_id")
    if not order_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="order_id не найден в webhook payload")

    raw_status = payload.get("status", "unknown")
    status_value = raw_status.lower() if isinstance(raw_status, str) else "unknown"
    invoice_id = payload.get("uuid")

    updated = update_from_webhook(
        order_id=order_id,
        status=status_value,
        provider_invoice_id=invoice_id,
        provider_payload=payload if isinstance(payload, dict) else {"raw": str(payload)},
    )

    if not updated:
        return {"status": "accepted_unmatched_order"}

    return {"status": "ok"}


@router.get("/webhook")
async def heleket_webhook_redirect(request: Request):
    success_url = HELEKET_SUCCESS_URL or "/successful-payment"
    order_id = request.query_params.get("order_id", "")
    target = _append_query_params(success_url, {"order_id": order_id})
    return RedirectResponse(url=target, status_code=status.HTTP_307_TEMPORARY_REDIRECT)


@router.get("/invoice/latest", response_model=Dict[str, Any])
async def get_latest_invoice_status(user_id: str = Depends(get_current_user)):
    invoice = get_latest_invoice_for_user(user_id)
    if invoice is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice не найден")
    return invoice


@router.get("/invoice/{order_id}", response_model=Dict[str, Any])
async def get_invoice_status(order_id: str, user_id: str = Depends(get_current_user)):
    invoice = get_invoice(order_id)
    if invoice is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice не найден")
    if str(invoice.get("user_id")) != str(user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ запрещен")
    return invoice
