"""
Repository — PostgreSQL.

Каждый модуль:
  users       — регистрация, поиск по telegram_id/token
  slaves      — slave-аккаунты пользователя
  signals     — входящие сигналы от MEXC master-аккаунта
  orders      — исходящие ордера на slave-аккаунты
  outbox      — transactional outbox (запись + чтение воркером)

Transactional outbox pattern:
  save_order_with_outbox() — в одной транзакции пишет orders + outbox_events.
  fetch_pending_outbox()   — воркер читает необработанные события.
  mark_outbox_processed()  — воркер помечает processed_at после публикации в Redis.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .database import get_db


# ===========================================================================
# Users 
# ===========================================================================

async def create_user(telegram_id: int, password_hash: str) -> Dict[str, Any]:
    async with get_db() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO users (telegram_id, password_hash)
            VALUES ($1, $2)
            RETURNING id, telegram_id, status, created_at, token
            """,
            telegram_id, password_hash,
        )
        return dict(row)


async def get_or_create_user(telegram_id: int) -> Dict[str, Any]:
    """Найти пользователя по telegram_id или создать нового без пароля."""
    async with get_db() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM users WHERE telegram_id = $1", telegram_id
        )
        if row:
            return dict(row)
        row = await conn.fetchrow(
            """
            INSERT INTO users (telegram_id, password_hash)
            VALUES ($1, '')
            RETURNING *
            """,
            telegram_id,
        )
        return dict(row)


async def get_user_by_telegram_id(telegram_id: int) -> Optional[Dict[str, Any]]:
    async with get_db() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM users WHERE telegram_id = $1", telegram_id
        )
        return dict(row) if row else None


async def get_user_by_token(token: str) -> Optional[Dict[str, Any]]:
    async with get_db() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM users WHERE token = $1", token
        )
        return dict(row) if row else None


async def get_user_by_id(user_id: str) -> Optional[Dict[str, Any]]:
    async with get_db() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM users WHERE id = $1", uuid.UUID(user_id)
        )
        return dict(row) if row else None


async def set_user_token(user_id: str, token: str) -> None:
    async with get_db() as conn:
        await conn.execute(
            "UPDATE users SET token = $1 WHERE id = $2",
            token, uuid.UUID(user_id),
        )


async def set_user_status(user_id: str, status: str) -> None:
    async with get_db() as conn:
        await conn.execute(
            "UPDATE users SET status = $1 WHERE id = $2",
            status, uuid.UUID(user_id),
        )


# ===========================================================================
# Slave accounts
# ===========================================================================

async def create_slave(
    user_id: str,
    uid: str,
    account_type: str = 'slave',
    proxy: str = '',
    token: str = '',
) -> Dict[str, Any]:
    async with get_db() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO slave_accounts (user_id, uid, account_type, proxy, token)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING id, user_id, uid, account_type, proxy, token
            """,
            uuid.UUID(user_id), uid, account_type, proxy or None, token or None,
        )
        await conn.execute("SELECT pg_notify('trader_sync', $1)", user_id)
        return dict(row)


async def get_slaves(user_id: str) -> List[Dict[str, Any]]:
    async with get_db() as conn:
        rows = await conn.fetch(
            "SELECT id, user_id, uid, account_type, proxy, token FROM slave_accounts WHERE user_id = $1",
            uuid.UUID(user_id),
        )
        return [dict(r) for r in rows]


async def get_slave_by_id(slave_id: str) -> Optional[Dict[str, Any]]:
    async with get_db() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM slave_accounts WHERE id = $1", uuid.UUID(slave_id)
        )
        return dict(row) if row else None


async def delete_slave(account_id: str, user_id: str) -> bool:
    """Удаляет аккаунт. Возвращает True если запись была найдена и удалена."""
    async with get_db() as conn:
        result = await conn.execute(
            "DELETE FROM slave_accounts WHERE id = $1 AND user_id = $2",
            uuid.UUID(account_id), uuid.UUID(user_id),
        )
        deleted = result == "DELETE 1"
        if deleted:
            await conn.execute("SELECT pg_notify('trader_sync', $1)", user_id)
        return deleted


async def update_slave(
    account_id: str,
    user_id: str,
    uid: str,
    account_type: str,
    proxy: str = '',
    token: str = '',
) -> Optional[Dict[str, Any]]:
    """Обновляет аккаунт пользователя. Возвращает запись или None, если не найдена."""
    async with get_db() as conn:
        row = await conn.fetchrow(
            """
            UPDATE slave_accounts
            SET uid = $1,
                account_type = $2,
                proxy = $3,
                token = $4
            WHERE id = $5 AND user_id = $6
            RETURNING id, user_id, uid, account_type, proxy, token
            """,
            uid,
            account_type,
            proxy or None,
            token or None,
            uuid.UUID(account_id),
            uuid.UUID(user_id),
        )
        if row:
            await conn.execute("SELECT pg_notify('trader_sync', $1)", user_id)
        return dict(row) if row else None


async def get_all_account_groups() -> Dict[str, Any]:
    """
    Возвращает все аккаунты из БД, сгруппированные по user_id.
    Формат: { user_id_str: {"master": row | None, "slaves": [row, ...]} }
    Используется trader-сервисом для запуска Trader-экземпляров.
    """
    async with get_db() as conn:
        rows = await conn.fetch(
            "SELECT id, user_id, uid, account_type, proxy, token FROM slave_accounts WHERE token IS NOT NULL AND token != ''"
        )
        groups: Dict[str, Any] = {}
        for r in rows:
            uid = str(r["user_id"])
            if uid not in groups:
                groups[uid] = {"master": None, "slaves": []}
            d = dict(r)
            if d["account_type"] == "master":
                groups[uid]["master"] = d
            else:
                groups[uid]["slaves"].append(d)
        return groups


def _normalize_number_text(value: Any, default: float = 0.0) -> str:
    try:
        out = float(value)
    except (TypeError, ValueError):
        out = float(default or 0.0)
    out = max(0.0, out)
    if out.is_integer():
        return str(int(out))
    return f"{out:.6f}".rstrip("0").rstrip(".")


def _parse_bool_text(value: Any, default: bool = False) -> str:
    if value is None:
        return "1" if default else "0"
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return "1"
    if text in {"0", "false", "no", "off"}:
        return "0"
    return "1" if default else "0"


def _normalize_delay_fields(source: Dict[str, Any], mode: str, fallback_delay: str) -> tuple[str, str, str, str]:
    legacy_delay = _normalize_number_text(source.get("delay", fallback_delay), default=0.0)
    min_text = _normalize_number_text(source.get("delay_min", legacy_delay), default=float(legacy_delay or "0"))
    max_text = _normalize_number_text(source.get("delay_max", legacy_delay), default=float(min_text or "0"))

    min_num = float(min_text or "0")
    max_num = float(max_text or "0")
    if max_num < min_num:
        min_num, max_num = max_num, min_num
        min_text = _normalize_number_text(min_num, default=0.0)
        max_text = _normalize_number_text(max_num, default=0.0)

    raw_enabled = source.get("delay_enabled")
    if raw_enabled is None or str(raw_enabled).strip() == "":
        # Backward compatibility: legacy params-режим считался с включенной delay,
        # в copy-режиме delay по умолчанию выключен.
        enabled = "1" if (mode != "copy" and max_num > 0.0) else "0"
    else:
        enabled = _parse_bool_text(raw_enabled, default=False)

    legacy_out = max_text if min_text == max_text else f"{min_text}-{max_text}"
    return legacy_out, enabled, min_text, max_text


async def get_trading_settings(user_id: str) -> Dict[str, Any]:
    defaults = {
        "mode": "copy",
        "leverage": "1",
        "amount": "10",
        "delay": "1-2",
        "delay_enabled": "0",
        "delay_min": "1",
        "delay_max": "2",
        "tpsl": "5",
    }
    async with get_db() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM trading_settings WHERE user_id = $1",
            uuid.UUID(user_id),
        )
        if not row:
            return {"current": dict(defaults), "defaults": dict(defaults)}

        data = dict(row)
        current_mode = str(data.get("mode") or "copy").lower()
        if current_mode == "params_default":
            current_mode = "params_current"
            current_source = {
                "leverage": data["default_leverage"],
                "amount": data["default_amount"],
                "delay": data["default_delay"],
                "delay_enabled": data.get("default_delay_enabled"),
                "delay_min": data.get("default_delay_min"),
                "delay_max": data.get("default_delay_max"),
                "tpsl": data["default_tpsl"],
            }
        else:
            if current_mode not in ("copy", "params_current"):
                current_mode = "copy"
            current_source = {
                "leverage": data["leverage"],
                "amount": data["amount"],
                "delay": data["delay_seconds"],
                "delay_enabled": data.get("delay_enabled"),
                "delay_min": data.get("delay_min"),
                "delay_max": data.get("delay_max"),
                "tpsl": data["tpsl_percent"],
            }

        current_delay, current_delay_enabled, current_delay_min, current_delay_max = _normalize_delay_fields(
            current_source,
            current_mode,
            str(current_source.get("delay") or "0"),
        )

        default_mode = str(data.get("default_mode") or current_mode).lower()
        if default_mode == "params_default":
            default_mode = "params_current"
        if default_mode not in ("copy", "params_current"):
            default_mode = current_mode

        defaults_source = {
            "delay": data.get("default_delay", current_delay),
            "delay_enabled": data.get("default_delay_enabled"),
            "delay_min": data.get("default_delay_min"),
            "delay_max": data.get("default_delay_max"),
        }
        default_delay, default_delay_enabled, default_delay_min, default_delay_max = _normalize_delay_fields(
            defaults_source,
            default_mode,
            str(defaults_source.get("delay") or current_delay),
        )

        return {
            "current": {
                "mode": current_mode,
                "leverage": current_source["leverage"],
                "amount": current_source["amount"],
                "delay": current_delay,
                "delay_enabled": current_delay_enabled,
                "delay_min": current_delay_min,
                "delay_max": current_delay_max,
                "tpsl": current_source["tpsl"],
            },
            "defaults": {
                "mode": default_mode,
                "leverage": data["default_leverage"],
                "amount": data["default_amount"],
                "delay": default_delay,
                "delay_enabled": default_delay_enabled,
                "delay_min": default_delay_min,
                "delay_max": default_delay_max,
                "tpsl": data["default_tpsl"],
            },
        }


async def save_trading_settings(user_id: str, current: Dict[str, str], defaults: Dict[str, str] | None = None) -> Dict[str, Any]:
    current_mode = str(current.get("mode", "copy") or "copy").lower()
    if current_mode == "params_default":
        current_mode = "params_current"
    valid_modes = ("copy", "params_current")
    if current_mode not in valid_modes:
        current_mode = "copy"

    current_leverage = str(current.get("leverage", "1") or "1")
    current_amount = str(current.get("amount", "10") or "10")
    current_tpsl = str(current.get("tpsl", "5") or "5")
    current_delay, current_delay_enabled, current_delay_min, current_delay_max = _normalize_delay_fields(
        current,
        current_mode,
        str(current.get("delay", "0") or "0"),
    )

    defaults = defaults or {}
    default_mode = current_mode
    default_leverage = str(defaults.get("leverage", current_leverage) or current_leverage)
    default_amount = str(defaults.get("amount", current_amount) or current_amount)
    default_tpsl = str(defaults.get("tpsl", current_tpsl) or current_tpsl)
    default_delay, default_delay_enabled, default_delay_min, default_delay_max = _normalize_delay_fields(
        defaults,
        default_mode,
        str(defaults.get("delay", current_delay) or current_delay),
    )

    async with get_db() as conn:
        await conn.execute(
            """
            INSERT INTO trading_settings (
                user_id, mode, leverage, amount, delay_seconds, tpsl_percent,
                delay_enabled, delay_min, delay_max,
                default_mode, default_leverage, default_amount, default_delay, default_tpsl,
                default_delay_enabled, default_delay_min, default_delay_max,
                updated_at
            )
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,NOW())
            ON CONFLICT (user_id) DO UPDATE SET
                mode = EXCLUDED.mode,
                leverage = EXCLUDED.leverage,
                amount = EXCLUDED.amount,
                delay_seconds = EXCLUDED.delay_seconds,
                tpsl_percent = EXCLUDED.tpsl_percent,
                delay_enabled = EXCLUDED.delay_enabled,
                delay_min = EXCLUDED.delay_min,
                delay_max = EXCLUDED.delay_max,
                default_mode = EXCLUDED.default_mode,
                default_leverage = EXCLUDED.default_leverage,
                default_amount = EXCLUDED.default_amount,
                default_delay = EXCLUDED.default_delay,
                default_tpsl = EXCLUDED.default_tpsl,
                default_delay_enabled = EXCLUDED.default_delay_enabled,
                default_delay_min = EXCLUDED.default_delay_min,
                default_delay_max = EXCLUDED.default_delay_max,
                updated_at = NOW()
            """,
            uuid.UUID(user_id),
            current_mode,
            current_leverage,
            current_amount,
            current_delay,
            current_tpsl,
            current_delay_enabled,
            current_delay_min,
            current_delay_max,
            default_mode,
            default_leverage,
            default_amount,
            default_delay,
            default_tpsl,
            default_delay_enabled,
            default_delay_min,
            default_delay_max,
        )
    return await get_trading_settings(user_id)


# ===========================================================================
# Signals  (входящие от MEXC master-аккаунта)
# ===========================================================================

async def save_signal(
    user_id: str,
    symbol: str,
    side: str,
    type: str,
    price: float | None = None,
    quantity: float | None = None,
    status: str | None = None,
    external_id: str | None = None,
    order_id: str | None = None,
    position_id: str | None = None,
    vol: float | None = None,
    deal_avg_price: float | None = None,
    deal_vol: float | None = None,
    state: int | None = None,
    leverage: int | None = None,
    profit: float | None = None,
    total_fee: float | None = None,
    fee_currency: str | None = None,
) -> Dict[str, Any]:
    async with get_db() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO signals
                (user_id, symbol, side, type, price, quantity, status,
                 external_id, order_id, position_id, vol, deal_avg_price,
                 deal_vol, state, leverage, profit, total_fee, fee_currency)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18)
            RETURNING *
            """,
            uuid.UUID(user_id), symbol, side, type, price, quantity, status,
            external_id, order_id, position_id, vol, deal_avg_price,
            deal_vol, state, leverage, profit, total_fee, fee_currency,
        )
        return dict(row)


async def get_signals(user_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    async with get_db() as conn:
        rows = await conn.fetch(
            "SELECT * FROM signals WHERE user_id = $1 ORDER BY created_at DESC LIMIT $2",
            uuid.UUID(user_id), limit,
        )
        return [dict(r) for r in rows]


# ===========================================================================
# Fills  (частичные исполнения ордеров)
# ===========================================================================

async def save_fill(
    user_id: str,
    wallet_name: str,
    symbol: str,
    side: int,
    qty: float,
    price: float,
    fee: float = 0.0,
    fill_id: str | None = None,
    ts_ms: int | None = None,
) -> Dict[str, Any]:
    ts = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc) if ts_ms else None
    async with get_db() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO fills (user_id, wallet_name, symbol, side, qty, price, fee, fill_id, ts)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, COALESCE($9, NOW()))
            ON CONFLICT (fill_id) WHERE fill_id IS NOT NULL DO NOTHING
            RETURNING *
            """,
            uuid.UUID(user_id), wallet_name, symbol, side,
            qty, price, fee, fill_id or None, ts,
        )
        return dict(row) if row else {}


async def get_fills(user_id: str, limit: int = 500) -> List[Dict[str, Any]]:
    async with get_db() as conn:
        rows = await conn.fetch(
            "SELECT * FROM fills WHERE user_id = $1 ORDER BY ts DESC LIMIT $2",
            uuid.UUID(user_id), limit,
        )
        return [dict(r) for r in rows]


# ===========================================================================
# Closed positions  (закрытые позиции с realized PnL )
# ===========================================================================

async def save_closed_position(
    user_id: str,
    wallet_name: str,
    symbol: str,
    direction: str,
    qty_closed: float,
    entry_avg: float,
    exit_avg: float,
    realized_pnl: float,
    fees: float = 0.0,
    roi: float | None = None,
) -> Dict[str, Any]:
    async with get_db() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO closed_positions
                (user_id, wallet_name, symbol, direction, qty_closed,
                 entry_avg, exit_avg, realized_pnl, fees, roi)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
            RETURNING *
            """,
            uuid.UUID(user_id), wallet_name, symbol, direction,
            qty_closed, entry_avg, exit_avg, realized_pnl, fees, roi,
        )
        return dict(row)


async def get_closed_positions(user_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    async with get_db() as conn:
        rows = await conn.fetch(
            "SELECT * FROM closed_positions WHERE user_id = $1 ORDER BY closed_at DESC LIMIT $2",
            uuid.UUID(user_id), limit,
        )
        return [dict(r) for r in rows]


# ===========================================================================
# Orders  (исходящие на slave-аккаунты) + Transactional Outbox
# ===========================================================================

async def save_order_with_outbox(
    master_user_id: str,
    slave_user_id: str,
    symbol: str,
    side: str,
    type: str,
    price: float | None = None,
    quantity: float | None = None,
    status: str | None = None,
    external_id: str | None = None,
    order_id: str | None = None,
    position_id: str | None = None,
    vol: float | None = None,
    deal_avg_price: float | None = None,
    deal_vol: float | None = None,
    state: int | None = None,
    leverage: int | None = None,
    profit: float | None = None,
    total_fee: float | None = None,
    fee_currency: str | None = None,
) -> Dict[str, Any]:
    """
    Атомарно (в одной транзакции):
      1. Создаёт запись в orders
      2. Пишет событие в outbox_events

    Воркер потом читает outbox и публикует в Redis.
    """
    async with get_db() as conn:
        async with conn.transaction():
            order = await conn.fetchrow(
                """
                INSERT INTO orders
                    (master_user_id, slave_user_id, symbol, side, type,
                     price, quantity, status, external_id,
                     order_id, position_id, vol, deal_avg_price,
                     deal_vol, state, leverage, profit, total_fee, fee_currency)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19)
                RETURNING *
                """,
                uuid.UUID(master_user_id), uuid.UUID(slave_user_id),
                symbol, side, type, price, quantity, status, external_id,
                order_id, position_id, vol, deal_avg_price, deal_vol,
                state, leverage, profit, total_fee, fee_currency,
            )

            payload = {k: str(v) if isinstance(v, uuid.UUID) else v
                       for k, v in dict(order).items()}

            await conn.execute(
                """
                INSERT INTO outbox_events
                    (aggregate_type, aggregate_id, event_type, payload)
                VALUES ('order', $1, 'order.created', $2::jsonb)
                """,
                order["id"],
                json.dumps(payload, default=str),
            )

        return dict(order)


async def get_orders(master_user_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    async with get_db() as conn:
        rows = await conn.fetch(
            """SELECT * FROM orders
               WHERE master_user_id = $1
               ORDER BY created_at DESC LIMIT $2""",
            uuid.UUID(master_user_id), limit,
        )
        return [dict(r) for r in rows]


async def update_order_status(
    order_id: str, status: str, state: int | None = None
) -> None:
    """Обновить статус ордера и создать событие в outbox."""
    async with get_db() as conn:
        async with conn.transaction():
            await conn.execute(
                """UPDATE orders
                   SET status = $1, state = COALESCE($2, state),
                       updated_at = NOW()
                   WHERE id = $3""",
                status, state, uuid.UUID(order_id),
            )
            await conn.execute(
                """INSERT INTO outbox_events
                       (aggregate_type, aggregate_id, event_type, payload)
                   VALUES ('order', $1, 'order.status_updated',
                           jsonb_build_object('order_id', $1::text,
                                              'status', $2,
                                              'state', $3))""",
                uuid.UUID(order_id), status, state,
            )


# ===========================================================================
# Outbox worker helpers
# ===========================================================================

async def get_pnl_summary(user_id: str) -> Dict[str, Any]:
    """
    Считает общий реализованный PnL из таблицы closed_positions.

      realized_pnl = SUM(realized_pnl)
      total_fees   = SUM(fees)
    roi_percent  = среднее roi по закрытым позициям (где известен), в процентах
    """
    async with get_db() as conn:
        row = await conn.fetchrow(
            """
            SELECT
                COALESCE(SUM(realized_pnl), 0)                        AS realized_pnl,
                COALESCE(SUM(fees),         0)                        AS total_fees,
                AVG(roi) FILTER (WHERE roi IS NOT NULL)               AS avg_roi
            FROM closed_positions
            WHERE user_id = $1
            """,
            uuid.UUID(user_id),
        )
        realized_pnl = float(row["realized_pnl"] or 0)
        total_fees   = float(row["total_fees"]   or 0)
        # В БД roi хранится как доля (0.01 == 1%). Для API возвращаем проценты.
        avg_roi_ratio = float(row["avg_roi"] or 0)
        return {
            "realized_pnl": round(realized_pnl, 2),
            "total_fees":   round(total_fees, 2),
            "roi_percent":  round(avg_roi_ratio * 100.0, 2),
        }


async def get_pnl_chart(user_id: str, period: str) -> Dict[str, Any]:
    """
    Возвращает 7 бакетов PnL для графика.
    period: day | week | month | year
    """
    from datetime import timedelta
    now = datetime.now(tz=timezone.utc)

    if period == 'day':
        since = now.replace(hour=0, minute=0, second=0, microsecond=0)
        bucket_expr = "LEAST(FLOOR(EXTRACT(hour FROM closed_at AT TIME ZONE 'UTC') / 3.43)::int, 6)"
    elif period == 'week':
        since = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        bucket_expr = "(EXTRACT(isodow FROM closed_at) - 1)::int"
    elif period == 'month':
        since = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        bucket_expr = "LEAST(FLOOR((EXTRACT(day FROM closed_at) - 1) / 5)::int, 6)"
    elif period == 'year':
        since = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        bucket_expr = (
            "CASE (EXTRACT(month FROM closed_at))::int "
            "WHEN 1 THEN 0 WHEN 2 THEN 0 WHEN 3 THEN 1 WHEN 4 THEN 1 "
            "WHEN 5 THEN 2 WHEN 6 THEN 2 WHEN 7 THEN 3 WHEN 8 THEN 3 "
            "WHEN 9 THEN 4 WHEN 10 THEN 4 WHEN 11 THEN 5 ELSE 6 END"
        )
    else:
        return {"buckets": [0.0] * 7}

    async with get_db() as conn:
        rows = await conn.fetch(
            f"""
            SELECT {bucket_expr} AS bucket, SUM(realized_pnl) AS pnl
            FROM closed_positions
            WHERE user_id = $1 AND closed_at >= $2
            GROUP BY bucket
            ORDER BY bucket
            """,
            uuid.UUID(user_id), since,
        )
    buckets = [0.0] * 7
    for row in rows:
        b = int(row['bucket'])
        if 0 <= b < 7:
            buckets[b] = round(float(row['pnl']), 2)
    return {"buckets": buckets}


async def fetch_pending_outbox(batch_size: int = 50) -> List[Dict[str, Any]]:
    """
    Воркер вызывает это, чтобы получить необработанные события.
    Возвращает batch_size записей, отсортированных по created_at.
    """
    async with get_db() as conn:
        rows = await conn.fetch(
            """
            SELECT id, aggregate_type, aggregate_id, event_type, payload, created_at
            FROM outbox_events
            WHERE processed_at IS NULL
            ORDER BY created_at
            LIMIT $1
            """,
            batch_size,
        )
        return [dict(r) for r in rows]


async def mark_outbox_processed(event_ids: List[str]) -> None:
    """Пометить события как обработанные после публикации в Redis."""
    if not event_ids:
        return
    uuids = [uuid.UUID(eid) for eid in event_ids]
    async with get_db() as conn:
        await conn.execute(
            "UPDATE outbox_events SET processed_at = NOW() WHERE id = ANY($1::uuid[])",
            uuids,
        )


# ===========================================================================
# OTP sessions
# ===========================================================================

async def create_otp_session(
    telegram_id: int,
    otp_code: str,
    ttl_seconds: int = 300,
    max_attempts: int = 5,
) -> Dict[str, Any]:
    from datetime import timedelta
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)
    async with get_db() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO otp_sessions (telegram_id, otp_code, expires_at, attempts_left)
            VALUES ($1, $2, $3, $4)
            RETURNING id, telegram_id, session_id, expires_at, attempts_left
            """,
            telegram_id, otp_code, expires_at, max_attempts,
        )
        return dict(row)


async def get_active_otp_session(telegram_id: int) -> Optional[Dict[str, Any]]:
    async with get_db() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, telegram_id, otp_code, session_id, expires_at, attempts_left
            FROM otp_sessions
            WHERE telegram_id = $1 AND used = FALSE
            ORDER BY created_at DESC
            LIMIT 1
            """,
            telegram_id,
        )
        return dict(row) if row else None


async def decrement_otp_attempts(session_id: str) -> int:
    async with get_db() as conn:
        row = await conn.fetchrow(
            """
            UPDATE otp_sessions
            SET attempts_left = attempts_left - 1
            WHERE id = $1
            RETURNING attempts_left
            """,
            uuid.UUID(session_id),
        )
        return row["attempts_left"] if row else 0


async def invalidate_otp_sessions(telegram_id: int) -> None:
    async with get_db() as conn:
        await conn.execute(
            "UPDATE otp_sessions SET used = TRUE WHERE telegram_id = $1 AND used = FALSE",
            telegram_id,
        )


async def delete_otp_session(session_id: str) -> None:
    async with get_db() as conn:
        await conn.execute(
            "DELETE FROM otp_sessions WHERE id = $1",
            uuid.UUID(session_id),
        )


# ===========================================================================
# Refresh tokens
# ===========================================================================

async def create_refresh_token(
    user_id: str,
    session_id: str,
    jti: str,
    expires_at: datetime,
) -> Dict[str, Any]:
    async with get_db() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO refresh_tokens (user_id, session_id, jti, expires_at)
            VALUES ($1, $2, $3, $4)
            RETURNING id, jti, user_id, session_id, expires_at, revoked
            """,
            uuid.UUID(user_id), uuid.UUID(session_id), uuid.UUID(jti), expires_at,
        )
        return dict(row)


async def get_refresh_token_by_jti(jti: str) -> Optional[Dict[str, Any]]:
    async with get_db() as conn:
        row = await conn.fetchrow(
            "SELECT id, jti, user_id, session_id, expires_at, revoked FROM refresh_tokens WHERE jti = $1",
            uuid.UUID(jti),
        )
        return dict(row) if row else None


async def revoke_refresh_token(jti: str) -> None:
    async with get_db() as conn:
        await conn.execute(
            "UPDATE refresh_tokens SET revoked = TRUE WHERE jti = $1",
            uuid.UUID(jti),
        )


async def revoke_all_user_tokens(user_id: str) -> None:
    async with get_db() as conn:
        await conn.execute(
            "UPDATE refresh_tokens SET revoked = TRUE WHERE user_id = $1 AND revoked = FALSE",
            uuid.UUID(user_id),
        )


# ===========================================================================
# Auth log
# ===========================================================================

async def write_auth_log(
    event_type: str,
    telegram_id: Optional[int] = None,
    user_id: Optional[str] = None,
    detail: Optional[str] = None,
) -> None:
    async with get_db() as conn:
        await conn.execute(
            """
            INSERT INTO auth_log (telegram_id, user_id, event_type, detail)
            VALUES ($1, $2, $3, $4)
            """,
            telegram_id,
            uuid.UUID(user_id) if user_id else None,
            event_type,
            detail,
        )


