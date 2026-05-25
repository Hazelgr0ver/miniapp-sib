"""
Query handler — обрабатывает Request-Reply запросы из стрима {incoming}:query.

Поддерживаемые resource:
  orders    → get_orders(user_id)  → { rows: [...] }
  fills     → get_signals(user_id) → { rows: [...] }  (fills == сигналы от master)
  positions → get_orders(user_id)  → { rows: [...] }  (агрегированные позиции)

После обработки пишет ответ в Redis Key: response:{correlation_id}
через LPUSH + EXPIRE (30 с TTL).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict

from src.backend.db.repository import get_orders, get_signals, get_fills, get_closed_positions, get_slaves, create_slave, delete_slave, update_slave, get_pnl_summary, get_pnl_chart, get_trading_settings, save_trading_settings
from src.backend.consumer import trader_client

log = logging.getLogger(__name__)
_sync_trader_locks: Dict[str, asyncio.Lock] = {}
_sync_trader_pending: Dict[str, bool] = {}
_trading_paused: Dict[str, bool] = {}


def _parse_bool(value: Any, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_non_negative_float(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return max(0.0, float(default or 0.0))
    return max(0.0, out)


def _parse_delay_cfg(source: dict, mode: str) -> tuple[bool, float, float, float]:
    legacy_delay = _parse_non_negative_float(source.get("delay"), default=0.0)
    min_sec = _parse_non_negative_float(source.get("delay_min", legacy_delay), default=legacy_delay)
    max_sec = _parse_non_negative_float(source.get("delay_max", legacy_delay), default=min_sec)
    if max_sec < min_sec:
        min_sec, max_sec = max_sec, min_sec

    raw_enabled = source.get("delay_enabled")
    if raw_enabled is None or str(raw_enabled).strip() == "":
        # Backward compatibility: в legacy params-режиме delay считался включенным,
        # в copy-режиме delay по умолчанию был отключен.
        enabled = (mode != "copy") and max_sec > 0.0
    else:
        enabled = _parse_bool(raw_enabled, default=False)

    if not enabled:
        return False, 0.0, 0.0, 0.0
    return True, min_sec, max_sec, max_sec


def _sync_lock_for_user(user_id: str) -> asyncio.Lock:
    lock = _sync_trader_locks.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _sync_trader_locks[user_id] = lock
    return lock


def _to_wallet_cfg(row: dict, settings: dict | None = None) -> dict:
    cfg = {
        "name":  row.get("uid", ""),
        "token": row.get("token") or "",
        "proxy": row.get("proxy") or "",
    }
    if settings:
        cur = settings.get("current", {})
        mode = str(cur.get("mode") or "copy").lower()
        if mode == "params_default":
            mode = "params_current"

        def _parse_leverage(source: dict) -> int | None:
            try:
                lev = int(float(source.get("leverage") or 1)) or 1
                return lev if lev > 1 else None
            except (ValueError, TypeError):
                return None

        delay_enabled, delay_min_sec, delay_max_sec, delay_sec = _parse_delay_cfg(cur, mode)
        cfg["delay_enabled"] = delay_enabled
        cfg["delay_min_sec"] = delay_min_sec
        cfg["delay_max_sec"] = delay_max_sec
        cfg["delay_sec"] = delay_sec

        if mode == "copy":
            cfg["mode"] = "copy"
            # В copy-режиме не применяем пользовательские параметры,
            # включая leverage: слейв должен копировать мастера без своих настроек.
            cfg["leverage"] = None
            cfg["entry_amount_usdt"] = None
            cfg["tp_percent"] = None
            cfg["sl_percent"] = None
            cfg["copy_tp_sl_from_master"] = True
            return cfg

        source = cur
        cfg["mode"] = "params"

        cfg["leverage"] = _parse_leverage(source)
        try:
            amount = float(source.get("amount") or 0)
            cfg["entry_amount_usdt"] = amount if amount > 0 else None
        except (ValueError, TypeError):
            cfg["entry_amount_usdt"] = None
        try:
            # delay уже нормализован в _parse_delay_cfg
            cfg["delay_sec"] = delay_sec
        except (ValueError, TypeError):
            cfg["delay_sec"] = 0.0
        try:
            tpsl = float(source.get("tpsl") or 0)
            # tpsl=0 → None → copier скопирует TP/SL с мастера (старое поведение)
            cfg["tp_percent"] = tpsl if tpsl > 0 else None
            cfg["sl_percent"] = tpsl if tpsl > 0 else None
        except (ValueError, TypeError):
            cfg["tp_percent"] = None
            cfg["sl_percent"] = None
        cfg["copy_tp_sl_from_master"] = False
    return cfg


async def _sync_trader(user_id: str) -> None:
    """
    Вызывается после любого изменения аккаунтов.
    - Есть мастер + хотя бы 1 слейв → запустить/перезапустить трейдер.
    - Иначе → остановить (если запущен).
    """
    lock = _sync_lock_for_user(user_id)
    if lock.locked():
        _sync_trader_pending[user_id] = True
        log.info("auto sync_trader queued duplicate trigger user=%s", user_id)
        return

    async with lock:
        while True:
            _sync_trader_pending[user_id] = False

            accounts = await get_slaves(user_id)
            master   = next((a for a in accounts if a["account_type"] == "master"), None)
            slaves   = [a for a in accounts if a["account_type"] == "slave"]
            paused = _trading_paused.get(user_id, False)

            if paused:
                resp = await trader_client.stop_trader(user_id)
                log.info("manual/auto stop_trader user=%s result=%s (paused=true)", user_id, resp)
            elif master and slaves:
                settings = await get_trading_settings(user_id)
                master_cfg = _to_wallet_cfg(master)
                slaves_cfg = [_to_wallet_cfg(s, settings) for s in slaves]
                resp = await trader_client.start_trader(user_id, master_cfg, slaves_cfg)
                log.info("auto start_trader user=%s result=%s", user_id, resp)
            else:
                resp = await trader_client.stop_trader(user_id)
                log.info("auto stop_trader  user=%s result=%s (master=%s slaves=%d)",
                         user_id, resp, bool(master), len(slaves))

            if not _sync_trader_pending.get(user_id, False):
                break
            log.info("auto sync_trader processing queued trigger user=%s", user_id)

REPLY_TTL = 30  # секунд TTL на ключ ответа


async def _push_reply(client, correlation_id: str, payload: Dict[str, Any]) -> None:
    key = f"response:{{{correlation_id}}}"
    await client.lpush(key, json.dumps(payload, default=str))
    await client.expire(key, REPLY_TTL)


# ---------------------------------------------------------------------------
# Serialise asyncpg Record-like dicts to plain JSON-safe types
# ---------------------------------------------------------------------------

def _serialize_rows(rows) -> list:
    return [
        {k: str(v) if not isinstance(v, (str, int, float, bool, type(None))) else v
         for k, v in row.items()}
        for row in rows
    ]


class QueryHandler:
    def __init__(self, client) -> None:
        self.client = client

    async def handle(self, data: Dict[str, Any]) -> None:
        correlation_id = data.get("correlation_id", "")
        action         = data.get("action", "query")
        resource       = data.get("resource", "")
        user_id        = data.get("user_id", "")

        if not correlation_id:
            log.warning("query_handler: нет correlation_id, игнорируем")
            return

        try:
            if action == "create_account":
                reply = await self._create_account(data)
            elif action == "update_account":
                reply = await self._update_account(data)
            elif action == "delete_account":
                reply = await self._delete_account(data)
            elif action == "save_trading_settings":
                reply = await self._save_trading_settings(data)
            elif action == "get_trading_running":
                reply = await self._get_trading_running(data)
            elif action == "set_trading_running":
                reply = await self._set_trading_running(data)
            elif action == "close_all_positions":
                reply = await self._close_all_positions(data)
            else:
                reply = await self._fetch(resource, user_id, data.get("period", "week"))
        except Exception as exc:
            log.exception("query_handler: ошибка action=%s resource=%s user_id=%s", action, resource, user_id)
            reply = {"error": str(exc)}

        await _push_reply(self.client, correlation_id, reply)

    async def _fetch(self, resource: str, user_id: str, period: str = "week") -> Dict[str, Any]:
        if resource == "orders":
            rows = await get_orders(user_id)
            return {"rows": _serialize_rows(rows)}
        elif resource == "signals":
            rows = await get_signals(user_id)
            return {"rows": _serialize_rows(rows)}
        elif resource == "fills":
            rows = await get_fills(user_id)
            return {"rows": _serialize_rows(rows)}
        elif resource == "positions":
            rows = await get_closed_positions(user_id)
            return {"rows": _serialize_rows(rows)}
        elif resource == "accounts":
            rows = await get_slaves(user_id)
            return {"rows": _serialize_rows(rows)}
        elif resource == "pnl":
            return await get_pnl_summary(user_id)
        elif resource == "chart":
            return await get_pnl_chart(user_id, period)
        elif resource == "trading_settings":
            return await get_trading_settings(user_id)
        else:
            return {"error": f"Неизвестный resource: {resource}"}

    async def _create_account(self, data: Dict[str, Any]) -> Dict[str, Any]:
        user_id      = data.get("user_id", "")
        uid          = data.get("uid", "").strip()
        account_type = data.get("account_type", "slave").strip()
        proxy        = data.get("proxy", "").strip()
        token        = data.get("token", "").strip()
        if not uid:
            return {"error": "uid обязателен"}
        if account_type not in ("master", "slave"):
            return {"error": "account_type должен быть master или slave"}
        row = await create_slave(user_id, uid, account_type, proxy, token)
        log.info("create_account user=%s type=%s uid=%s account_id=%s", user_id, account_type, uid, row.get("id"))
        # Автозапуск трейдера: если теперь есть мастер + слейв — стартуем
        asyncio.create_task(_sync_trader(user_id))
        return {"account": _serialize_rows([row])[0]}

    async def _delete_account(self, data: Dict[str, Any]) -> Dict[str, Any]:
        user_id    = data.get("user_id", "")
        account_id = data.get("account_id", "").strip()
        if not account_id:
            return {"error": "account_id обязателен"}
        deleted = await delete_slave(account_id, user_id)
        if not deleted:
            return {"error": "Аккаунт не найден"}
        # Пересинхронизируем трейдер: перезапуск с обновлённым списком или остановка
        asyncio.create_task(_sync_trader(user_id))
        return {"deleted": True}

    async def _update_account(self, data: Dict[str, Any]) -> Dict[str, Any]:
        user_id      = data.get("user_id", "")
        account_id   = data.get("account_id", "").strip()
        uid          = data.get("uid", "").strip()
        account_type = data.get("account_type", "slave").strip()
        proxy        = data.get("proxy", "").strip()
        token        = data.get("token", "").strip()

        if not account_id:
            return {"error": "account_id обязателен"}
        if not uid:
            return {"error": "uid обязателен"}
        if account_type not in ("master", "slave"):
            return {"error": "account_type должен быть master или slave"}

        row = await update_slave(account_id, user_id, uid, account_type, proxy, token)
        if not row:
            return {"error": "Аккаунт не найден"}

        asyncio.create_task(_sync_trader(user_id))
        return {"account": _serialize_rows([row])[0]}

    async def _save_trading_settings(self, data: Dict[str, Any]) -> Dict[str, Any]:
        user_id = data.get("user_id", "")
        current = data.get("current") or {}
        defaults = data.get("defaults") or {}
        if isinstance(current, str):
            current = json.loads(current)
        if isinstance(defaults, str):
            defaults = json.loads(defaults)
        result = await save_trading_settings(user_id, current, defaults)
        # Важно: дожидаемся применения, чтобы переключение режима не терялось при быстрых кликах.
        await _sync_trader(user_id)
        return result

    async def _get_trading_running(self, data: Dict[str, Any]) -> Dict[str, Any]:
        user_id = data.get("user_id", "")
        paused = _trading_paused.get(user_id, False)
        accounts = await get_slaves(user_id)
        has_master = any(a.get("account_type") == "master" for a in accounts)
        slaves_count = sum(1 for a in accounts if a.get("account_type") == "slave")
        return {
            "running": (not paused) and has_master and slaves_count > 0,
            "paused": paused,
            "has_master": has_master,
            "slaves_count": slaves_count,
        }

    async def _set_trading_running(self, data: Dict[str, Any]) -> Dict[str, Any]:
        user_id = data.get("user_id", "")
        enabled = _parse_bool(data.get("enabled"), default=True)
        source = str(data.get("source") or "unknown").strip().lower()

        if source == "button":
            if enabled:
                log.info("запрос запуска копирования кнопкой: user=%s", user_id)
            else:
                log.info("запрос остановки копирования кнопкой: user=%s", user_id)
        else:
            log.info(
                "copying %s requested: user=%s source=%s",
                "start" if enabled else "stop",
                user_id,
                source,
            )

        _trading_paused[user_id] = not enabled
        await _sync_trader(user_id)
        result = await self._get_trading_running(data)
        result["enabled"] = enabled

        if source == "button":
            if enabled and result.get("running"):
                log.info("копирование запущено кнопкой: user=%s", user_id)
            elif not enabled:
                log.info("копирование остановлено кнопкой: user=%s", user_id)
            else:
                log.warning(
                    "запуск кнопкой не привел к running=true: user=%s has_master=%s slaves=%s",
                    user_id,
                    result.get("has_master"),
                    result.get("slaves_count"),
                )

        return result

    async def _close_all_positions(self, data: Dict[str, Any]) -> Dict[str, Any]:
        user_id = data.get("user_id", "")
        source = str(data.get("source") or "unknown").strip().lower()
        log.info("close_all_positions requested: user=%s source=%s", user_id, source)

        result = await trader_client.close_all_positions(user_id)
        if isinstance(result, dict):
            result.setdefault("source", source)
        return result
