import json
import logging
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional

log = logging.getLogger(__name__)

DB_PATH = os.getenv("PAYMENTS_DB_PATH", "/tmp/payments.db")

_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


PAID_STATUSES = {"paid", "success", "completed"}
SUBSCRIPTION_DAYS = 30


def init_db() -> None:
    with _lock:
        conn = _conn()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS payments (
                    order_id          TEXT PRIMARY KEY,
                    user_id           TEXT,
                    plan_id           INTEGER,
                    amount            TEXT,
                    currency          TEXT,
                    status            TEXT,
                    payment_url       TEXT,
                    provider_invoice_id TEXT,
                    provider_payload  TEXT,
                    accounts_limit    INTEGER NOT NULL DEFAULT 0,
                    created_at        TEXT NOT NULL,
                    updated_at        TEXT NOT NULL
                )
                """
            )
            try:
                conn.execute("ALTER TABLE payments ADD COLUMN accounts_limit INTEGER NOT NULL DEFAULT 0")
            except Exception:
                pass
            conn.commit()
        finally:
            conn.close()


def save_invoice(
    *,
    order_id: str,
    user_id: str,
    plan_id: int,
    amount: str,
    currency: str,
    payment_url: str,
    status: str,
    provider_payload: Dict[str, Any],
    accounts_limit: int = 0,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _lock:
        conn = _conn()
        try:
            conn.execute(
                """
                INSERT INTO payments (
                    order_id, user_id, plan_id, amount, currency, status,
                    payment_url, provider_payload, accounts_limit, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(order_id) DO UPDATE SET
                    user_id=excluded.user_id,
                    plan_id=excluded.plan_id,
                    amount=excluded.amount,
                    currency=excluded.currency,
                    status=excluded.status,
                    payment_url=excluded.payment_url,
                    provider_payload=excluded.provider_payload,
                    accounts_limit=excluded.accounts_limit,
                    updated_at=excluded.updated_at
                """,
                (
                    order_id,
                    user_id,
                    int(plan_id),
                    str(amount),
                    str(currency),
                    str(status),
                    str(payment_url),
                    json.dumps(provider_payload, ensure_ascii=True),
                    int(accounts_limit),
                    now,
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()


def get_active_subscription(user_id: str) -> Optional[Dict[str, Any]]:
    """Возвращает активную подписку пользователя или None."""
    from datetime import timedelta
    with _lock:
        conn = _conn()
        try:
            row = conn.execute(
                """
                SELECT order_id, plan_id, accounts_limit, amount, updated_at
                FROM payments
                WHERE user_id = ?
                  AND status IN ('paid', 'success', 'completed')
                  AND accounts_limit > 0
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (str(user_id),),
            ).fetchone()
            if row is None:
                return None

            paid_at_str = row["updated_at"]
            try:
                paid_at = datetime.fromisoformat(paid_at_str)
            except Exception:
                return None

            expires_at = paid_at + timedelta(days=SUBSCRIPTION_DAYS)
            now = datetime.now(timezone.utc)
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if now > expires_at:
                return None

            return {
                "active": True,
                "accounts_limit": row["accounts_limit"],
                "expires_at": expires_at.isoformat(),
                "days_left": max(0, (expires_at - now).days),
            }
        finally:
            conn.close()


def update_from_webhook(
    *,
    order_id: str,
    status: str,
    provider_invoice_id: Optional[str],
    provider_payload: Dict[str, Any],
) -> bool:
    now = datetime.now(timezone.utc).isoformat()
    with _lock:
        conn = _conn()
        try:
            cur = conn.execute(
                """
                UPDATE payments
                SET
                    status = ?,
                    provider_invoice_id = COALESCE(?, provider_invoice_id),
                    provider_payload = ?,
                    updated_at = ?
                WHERE order_id = ?
                """,
                (
                    str(status),
                    provider_invoice_id,
                    json.dumps(provider_payload, ensure_ascii=True),
                    now,
                    order_id,
                ),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def get_invoice(order_id: str) -> Optional[Dict[str, Any]]:
    with _lock:
        conn = _conn()
        try:
            row = conn.execute(
                """
                SELECT
                    order_id, user_id, plan_id, amount, currency, status,
                    payment_url, provider_invoice_id, provider_payload,
                    created_at, updated_at
                FROM payments
                WHERE order_id = ?
                """,
                (order_id,),
            ).fetchone()
            if row is None:
                return None

            payload_raw = row["provider_payload"]
            try:
                payload = json.loads(payload_raw) if payload_raw else {}
            except Exception:
                payload = {}

            return {
                "order_id": row["order_id"],
                "user_id": row["user_id"],
                "plan_id": row["plan_id"],
                "amount": row["amount"],
                "currency": row["currency"],
                "status": row["status"],
                "payment_url": row["payment_url"],
                "provider_invoice_id": row["provider_invoice_id"],
                "provider_payload": payload,
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
        finally:
            conn.close()


def get_latest_invoice_for_user(user_id: str) -> Optional[Dict[str, Any]]:
    with _lock:
        conn = _conn()
        try:
            row = conn.execute(
                """
                SELECT
                    order_id, user_id, plan_id, amount, currency, status,
                    payment_url, provider_invoice_id, provider_payload,
                    created_at, updated_at
                FROM payments
                WHERE user_id = ?
                ORDER BY updated_at DESC, created_at DESC
                LIMIT 1
                """,
                (str(user_id),),
            ).fetchone()
            if row is None:
                return None

            payload_raw = row["provider_payload"]
            try:
                payload = json.loads(payload_raw) if payload_raw else {}
            except Exception:
                payload = {}

            return {
                "order_id": row["order_id"],
                "user_id": row["user_id"],
                "plan_id": row["plan_id"],
                "amount": row["amount"],
                "currency": row["currency"],
                "status": row["status"],
                "payment_url": row["payment_url"],
                "provider_invoice_id": row["provider_invoice_id"],
                "provider_payload": payload,
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
        finally:
            conn.close()


init_db()
