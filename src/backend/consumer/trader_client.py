"""
TraderClient — HTTP клиент для общения с trader primary/backup.

Логика active-passive:
    1) На каждом запросе сначала пробуем primary.
    2) Если primary недоступен/даёт 5xx, переключаемся на backup.
    3) При восстановлении primary следующий запрос снова пойдёт в primary
         (автоматический failback без дополнительного состояния).
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional

import httpx

TRADER_PRIMARY_URL = os.getenv(
    "TRADER_PRIMARY_URL",
    os.getenv("TRADER_URL", "http://trader-1:8001"),
).rstrip("/")
TRADER_BACKUP_URL = os.getenv("TRADER_BACKUP_URL", "http://trader-2:8001").rstrip("/")
TIMEOUT = float(os.getenv("TRADER_TIMEOUT_SEC", "10"))

log = logging.getLogger(__name__)


async def _post_to(base_url: str, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            resp = await client.post(f"{base_url}{path}", json=body)
            resp.raise_for_status()
            return resp.json()
    except Exception as exc:
        return {"error": str(exc)}


async def _post(path: str, body: Dict[str, Any]) -> Dict[str, Any]:
    # Всегда пробуем primary первым, чтобы автоматом вернуться на master после восстановления.
    primary_resp = await _post_to(TRADER_PRIMARY_URL, path, body)
    if "error" not in primary_resp:
        return primary_resp

    # Failover только при реальной деградации primary.
    primary_err = str(primary_resp.get("error", ""))
    can_failover = (
        "ConnectError" in primary_err
        or "ConnectTimeout" in primary_err
        or "ReadTimeout" in primary_err
        or "500" in primary_err
        or "502" in primary_err
        or "503" in primary_err
        or "504" in primary_err
        or "Name or service not known" in primary_err
        or "nodename nor servname" in primary_err
    )

    if can_failover and TRADER_BACKUP_URL and TRADER_BACKUP_URL != TRADER_PRIMARY_URL:
        backup_resp = await _post_to(TRADER_BACKUP_URL, path, body)
        if "error" not in backup_resp:
            log.warning("trader_client failover: primary unavailable, request sent to backup path=%s", path)
            return backup_resp
        log.error(
            "trader_client POST %s failed on both nodes: primary=%s backup=%s",
            path,
            primary_resp.get("error"),
            backup_resp.get("error"),
        )
        return {"error": f"primary: {primary_resp.get('error')}; backup: {backup_resp.get('error')}"}

    log.error("trader_client POST %s failed on primary: %s", path, primary_resp.get("error"))
    return primary_resp


async def start_trader(user_id: str, master: dict, slaves: list) -> Dict[str, Any]:
    try:
        # При failover на backup просим его синхронизироваться по БД перед стартом/рестартом.
        await _post("/sync", {})
    except Exception:
        pass
    return await _post("/trader/start", {"user_id": user_id, "master": master, "slaves": slaves})


async def stop_trader(user_id: str) -> Dict[str, Any]:
    return await _post("/trader/stop", {"user_id": user_id})


async def place_order(user_id: str, payload: dict) -> Dict[str, Any]:
    return await _post("/order/place", {"user_id": user_id, **payload})


async def cancel_orders(user_id: str, token: str, order_ids: List[str], proxy: Optional[str]) -> Dict[str, Any]:
    return await _post("/order/cancel", {"user_id": user_id, "token": token, "order_ids": order_ids, "proxy": proxy})


async def change_tpsl(user_id: str, token: str, order_id: str, tp: Optional[float], sl: Optional[float], proxy: Optional[str]) -> Dict[str, Any]:
    return await _post("/order/tpsl", {"user_id": user_id, "token": token, "order_id": order_id, "tp": tp, "sl": sl, "proxy": proxy})


async def stop_all_trades(user_id: str) -> Dict[str, Any]:
    return await _post("/action/stop-all", {"user_id": user_id})


async def cancel_all_orders(user_id: str) -> Dict[str, Any]:
    return await _post("/action/cancel-all", {"user_id": user_id})


async def close_all_positions(user_id: str) -> Dict[str, Any]:
    return await _post("/action/close-all", {"user_id": user_id})
