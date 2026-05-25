"""
Trader service — FastAPI + asyncio сервис торговой бизнес-логики.

Жизненный цикл (lifespan):
  1. Старт: init_db, LISTEN/NOTIFY подключение, первичная синхронизация.
  2. Фоновый loop: реагирует на pg_notify('trader_sync') и пересинхронизирует.
  3. Shutdown: останавливает все Trader-экземпляры, закрывает соединения.

Эндпоинты:
  GET  /health  — проверка доступности сервиса
  GET  /status  — список активных трейдеров
  POST /sync    — ручная принудительная синхронизация

Переменные окружения:
  DATABASE_URL  — строка подключения к PostgreSQL
  TRADER_PORT   — порт (по умолчанию 8001)
"""

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any, Dict, List, Optional

import asyncpg
import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, status as http_status
from pydantic import BaseModel

from src.backend.db.database import init_db, DATABASE_URL
from src.backend.db.repository import get_all_account_groups, get_trading_settings
from src.backend.consumer.trader_registry import TraderRegistry
from src.business.trading.models import Wallet
from src.business.trading.mexc_rest import MexcRest

log = logging.getLogger(__name__)
registry = TraderRegistry()
_rest = MexcRest()

TRADER_ROLE = os.getenv("TRADER_ROLE", "primary").strip().lower()
TRADER_PRIMARY_URL = os.getenv("TRADER_PRIMARY_URL", "http://trader-1:8001").rstrip("/")
STANDBY_PROBE_TIMEOUT_SEC = float(os.getenv("TRADER_STANDBY_PROBE_TIMEOUT_SEC", "1.5"))

_SIDE_MAP = {1: "buy", 2: "sell", 3: "sell", 4: "buy"}
_TYPE_MAP  = {1: "limit"}

_sync_lock = asyncio.Lock()
_last_standby_sync_ts = 0.0
_start_locks: Dict[str, asyncio.Lock] = {}


def _user_start_lock(user_id: str) -> asyncio.Lock:
    lock = _start_locks.get(user_id)
    if lock is None:
        lock = asyncio.Lock()
        _start_locks[user_id] = lock
    return lock


def _parse_non_negative_float(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return max(0.0, float(default or 0.0))
    return max(0.0, out)


def _resolve_delay_cfg(source: Dict[str, Any], mode: str) -> tuple[bool, float, float, float]:
    legacy_delay = _parse_non_negative_float(source.get("delay"), default=0.0)
    min_sec = _parse_non_negative_float(source.get("delay_min", legacy_delay), default=legacy_delay)
    max_sec = _parse_non_negative_float(source.get("delay_max", legacy_delay), default=min_sec)
    if max_sec < min_sec:
        min_sec, max_sec = max_sec, min_sec

    raw_enabled = source.get("delay_enabled")
    if raw_enabled is None or str(raw_enabled).strip() == "":
        enabled = (mode != "copy") and max_sec > 0.0
    else:
        text = str(raw_enabled).strip().lower()
        enabled = text in {"1", "true", "yes", "on"}

    if not enabled:
        return False, 0.0, 0.0, 0.0
    return True, min_sec, max_sec, max_sec


def _wallet_signature(w: Wallet) -> tuple:
    return (
        w.name,
        w.token,
        w.proxy or "",
        w.mode,
        round(float(w.qty_scale), 8),
        w.leverage,
        None if w.entry_amount_usdt is None else round(float(w.entry_amount_usdt), 8),
        round(float(w.delay_sec), 8),
        bool(w.delay_enabled),
        round(float(w.delay_min_sec), 8),
        round(float(w.delay_max_sec), 8),
        None if w.tp_percent is None else round(float(w.tp_percent), 8),
        None if w.sl_percent is None else round(float(w.sl_percent), 8),
        bool(w.copy_tp_sl_from_master),
    )


def _same_trader_config(active_trader: Any, master: Wallet, slaves: List[Wallet]) -> bool:
    try:
        if _wallet_signature(active_trader.master) != _wallet_signature(master):
            return False

        active_slaves = sorted((_wallet_signature(s) for s in active_trader.slaves), key=lambda x: x[0])
        req_slaves = sorted((_wallet_signature(s) for s in slaves), key=lambda x: x[0])
        return active_slaves == req_slaves
    except Exception:
        return False


async def _is_primary_healthy() -> bool:
    try:
        async with httpx.AsyncClient(timeout=STANDBY_PROBE_TIMEOUT_SEC) as client:
            resp = await client.get(f"{TRADER_PRIMARY_URL}/health")
            return resp.status_code == 200
    except Exception:
        return False


async def _ensure_active_node() -> None:
    global _last_standby_sync_ts
    if TRADER_ROLE != "standby":
        return

    # standby обслуживает запросы только при недоступности primary.
    if await _is_primary_healthy():
        raise HTTPException(
            status_code=http_status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="standby node: primary is healthy",
        )

    # После failover поднимаем состояние из БД (редко, чтобы не перегружать БД).
    now = time.time()
    if now - _last_standby_sync_ts > 5.0:
        await _sync_traders()
        _last_standby_sync_ts = now


async def _sync_traders() -> None:
    """Синхронизирует запущенные Trader-ы с текущим состоянием БД."""
    # Защита от гонки: NOTIFY и /trader/start могут приходить одновременно
    # без блокировки оба видят trader=None и запускают два экземпляра.
    async with _sync_lock:
        groups = await get_all_account_groups()

        for user_id, group in groups.items():
            master_row = group.get("master")
            slave_rows = group.get("slaves", [])

            if not master_row or not slave_rows:
                continue

            if registry.get(user_id) is not None:
                continue

            settings = await get_trading_settings(user_id)
            cur = settings.get("current", {})
            mode = str(cur.get("mode") or "copy").lower()
            if mode == "params_default":
                mode = "params_current"
            source = cur
            try:
                leverage  = int(float(source.get("leverage") or 1)) or 1
                amount    = float(source.get("amount") or 0) or None
                tpsl      = float(source.get("tpsl")  or 0) or None
            except (ValueError, TypeError):
                leverage, amount, tpsl = 1, None, None

            delay_enabled, delay_min_sec, delay_max_sec, delay_sec = _resolve_delay_cfg(source, mode)
            resolved_leverage = leverage if leverage > 1 else None

            master = Wallet(
                name=master_row.get("uid") or "master",
                token=master_row["token"],
                proxy=master_row.get("proxy"),
            )
            slaves = [
                Wallet(
                    name=r.get("uid") or f"slave_{i}",
                    token=r["token"],
                    proxy=r.get("proxy"),
                    mode=("copy" if mode == "copy" else "params"),
                    qty_scale=1.0,
                    leverage=resolved_leverage if mode != "copy" else None,
                    entry_amount_usdt=amount if mode != "copy" else None,
                    delay_sec=delay_sec,
                    delay_enabled=delay_enabled,
                    delay_min_sec=delay_min_sec,
                    delay_max_sec=delay_max_sec,
                    # В copy-режиме оставляем старое поведение: TP/SL от мастера
                    tp_percent=tpsl if mode != "copy" else None,
                    sl_percent=tpsl if mode != "copy" else None,
                    copy_tp_sl_from_master=(mode == "copy"),
                )
                for i, r in enumerate(slave_rows)
            ]

            try:
                await registry.start(user_id, master, slaves)
                log.info("Started trader: user=%s master=%s slaves=%d", user_id, master.name, len(slaves))
            except Exception as exc:
                log.error("Failed to start trader for user=%s: %s", user_id, exc)

        for uid in list(registry._traders.keys()):
            if uid not in groups or not groups[uid].get("master") or not groups[uid].get("slaves"):
                log.info("Stopping trader for user=%s (accounts removed from DB)", uid)
                await registry.stop(uid)


async def _listen_loop(notify_queue: asyncio.Queue) -> None:
    """Фоновый цикл: ждёт сигналов из очереди и вызывает _sync_traders."""
    while True:
        try:
            user_id = await notify_queue.get()
            log.info("NOTIFY: resync triggered by user=%s", user_id)
            await _sync_traders()
        except asyncio.CancelledError:
            break
        except Exception as exc:
            log.error("_sync_traders error: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(name)s — %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    await init_db()
    log.info("Trader service starting... role=%s", TRADER_ROLE)

    if TRADER_ROLE == "standby":
        log.info("Standby mode: background auto-sync disabled, waiting for failover requests")
        yield
        await registry.stop_all()
        log.info("Trader standby service stopped.")
        return

    listen_conn = await asyncpg.connect(DATABASE_URL)
    notify_queue: asyncio.Queue = asyncio.Queue()

    def _on_notify(conn, pid, channel, payload):
        log.info("NOTIFY received: channel=%s payload=%s", channel, payload)
        notify_queue.put_nowait(payload)

    await listen_conn.add_listener("trader_sync", _on_notify)
    await _sync_traders()
    log.info("Trader service ready — listening for DB changes via LISTEN/NOTIFY")

    loop_task = asyncio.create_task(_listen_loop(notify_queue))

    yield  # FastAPI принимает запросы

    loop_task.cancel()
    await asyncio.gather(loop_task, return_exceptions=True)
    await listen_conn.remove_listener("trader_sync", _on_notify)
    await listen_conn.close()
    await registry.stop_all()
    log.info("Trader service stopped.")


app = FastAPI(title="Trader Service", version="1.0.0", lifespan=lifespan)


@app.get("/health")
async def health() -> Dict[str, Any]:
    """Проверка доступности сервиса."""
    standby_ready = True
    if TRADER_ROLE == "standby":
        standby_ready = not await _is_primary_healthy()
    return {
        "status": "ok",
        "role": TRADER_ROLE,
        "standby_ready": standby_ready,
        "active_traders": len(registry._traders),
    }


@app.get("/status")
def status() -> Dict[str, Any]:
    """Список активных трейдеров по user_id."""
    return {
        "active_traders": list(registry._traders.keys()),
        "count": len(registry._traders),
    }


@app.post("/sync")
async def sync() -> Dict[str, Any]:
    """Ручная принудительная синхронизация трейдеров с БД."""
    await _ensure_active_node()
    await _sync_traders()
    return {"synced": True, "active_traders": list(registry._traders.keys())}


# ─── Модели запросов ────────────────────────────────────────────────────────

class WalletCfg(BaseModel):
    name: str = "wallet"
    token: str
    proxy: Optional[str] = None
    mode: Optional[str] = None
    qty_scale: float = 1.0
    leverage: Optional[int] = None
    entry_amount_usdt: Optional[float] = None
    delay_sec: float = 0.0
    delay_enabled: bool = False
    delay_min_sec: float = 0.0
    delay_max_sec: float = 0.0
    tp_percent: Optional[float] = None
    sl_percent: Optional[float] = None
    copy_tp_sl_from_master: bool = False

class StartRequest(BaseModel):
    user_id: str
    master: WalletCfg
    slaves: List[WalletCfg]

class UserRequest(BaseModel):
    user_id: str

class PlaceOrderRequest(BaseModel):
    user_id: str
    token: str
    symbol: str
    side: int
    vol: int
    type: int = 2
    price: Optional[float] = None
    tp: Optional[float] = None
    sl: Optional[float] = None
    leverage: int = 20
    proxy: Optional[str] = None
    external_oid: Optional[str] = None

class CancelOrdersRequest(BaseModel):
    user_id: str
    token: str
    order_ids: List[str]
    proxy: Optional[str] = None

class TpslRequest(BaseModel):
    user_id: str
    token: str
    order_id: str
    tp: Optional[float] = None
    sl: Optional[float] = None
    proxy: Optional[str] = None


# ─── Управление трейдером ────────────────────────────────────────────────────

@app.post("/trader/start")
async def trader_start(req: StartRequest) -> Dict[str, Any]:
    await _ensure_active_node()
    master = Wallet(name=req.master.name, token=req.master.token, proxy=req.master.proxy)
    slaves = [
        Wallet(
            name=s.name, token=s.token, proxy=s.proxy,
            mode=(
                "params"
                if (
                    str(s.mode).lower() == "params"
                    or (s.mode is None and not s.copy_tp_sl_from_master)
                )
                else "copy"
            ),
            qty_scale=s.qty_scale, leverage=s.leverage,
            entry_amount_usdt=s.entry_amount_usdt,
            delay_sec=s.delay_sec,
            delay_enabled=s.delay_enabled,
            delay_min_sec=s.delay_min_sec,
            delay_max_sec=s.delay_max_sec,
            tp_percent=s.tp_percent,
            sl_percent=s.sl_percent,
            copy_tp_sl_from_master=s.copy_tp_sl_from_master,
        )
        for s in req.slaves
    ]

    async with _sync_lock:
        async with _user_start_lock(req.user_id):
            current = registry.get(req.user_id)
            if current is not None and _same_trader_config(current, master, slaves):
                log.info("trader_start no-op user=%s (config unchanged)", req.user_id)
                return {"started": True, "user_id": req.user_id, "reused": True}

            if current is not None:
                await registry.stop(req.user_id)

            await registry.start(req.user_id, master, slaves)

    return {"started": True, "user_id": req.user_id, "reused": False}


@app.post("/trader/stop")
async def trader_stop(req: UserRequest) -> Dict[str, Any]:
    await _ensure_active_node()

    async with _sync_lock:
        async with _user_start_lock(req.user_id):
            await registry.stop(req.user_id)

    return {"stopped": True, "user_id": req.user_id}


# ─── Ордера ──────────────────────────────────────────────────────────────────

_SIDE_LABEL = {1: "LONG_OPEN", 2: "SHORT_CLOSE", 3: "SHORT_OPEN", 4: "LONG_CLOSE"}

@app.post("/order/place")
async def order_place(req: PlaceOrderRequest) -> Dict[str, Any]:
    await _ensure_active_node()
    if req.type == 1 and req.price is not None:
        resp = await _rest.place_limit_with_tpsl(
            token=req.token, symbol=req.symbol,
            side_open=_SIDE_LABEL.get(req.side, "LONG_OPEN"),
            price=Decimal(str(req.price)), vol=req.vol, leverage=req.leverage,
            tp_price=Decimal(str(req.tp)) if req.tp else None,
            sl_price=Decimal(str(req.sl)) if req.sl else None,
            external_oid=req.external_oid, proxy=req.proxy,
        )
    else:
        resp = await _rest.place_market(
            token=req.token, symbol=req.symbol, side_code=req.side,
            vol=req.vol, external_oid=req.external_oid or "", proxy=req.proxy,
        )
    return {"result": resp}


@app.post("/order/cancel")
async def order_cancel(req: CancelOrdersRequest) -> Dict[str, Any]:
    await _ensure_active_node()
    resp = await _rest.cancel_orders_by_ids(req.token, req.order_ids, req.proxy)
    return {"result": resp}


@app.post("/order/tpsl")
async def order_tpsl(req: TpslRequest) -> Dict[str, Any]:
    await _ensure_active_node()
    resp = await _rest.change_tpsl(req.token, req.order_id, req.sl, req.tp, req.proxy)
    return {"result": resp}


# ─── Действия над активным трейдером ─────────────────────────────────────────

@app.post("/action/stop-all")
async def action_stop_all(req: UserRequest) -> Dict[str, Any]:
    await _ensure_active_node()
    trader = registry.get(req.user_id)
    if trader is None:
        return {"error": f"no active trader for user={req.user_id}"}
    await trader.stop_all_trades()
    registry._traders.pop(req.user_id, None)
    return {"stopped": True, "user_id": req.user_id}


@app.post("/action/cancel-all")
async def action_cancel_all(req: UserRequest) -> Dict[str, Any]:
    await _ensure_active_node()
    trader = registry.get(req.user_id)
    if trader is None:
        return {"error": f"no active trader for user={req.user_id}"}
    await trader.cancel_all_orders()
    return {"cancelled": True, "user_id": req.user_id}


@app.post("/action/close-all")
async def action_close_all(req: UserRequest) -> Dict[str, Any]:
    await _ensure_active_node()
    trader = registry.get(req.user_id)
    if trader is None:
        return {"error": f"no active trader for user={req.user_id}"}

    result = await trader.close_all_positions()
    result["user_id"] = req.user_id
    return result


if __name__ == "__main__":
    port = int(os.getenv("TRADER_PORT", "8001"))
    uvicorn.run("src.trader.main:app", host="0.0.0.0", port=port, log_level="info")
