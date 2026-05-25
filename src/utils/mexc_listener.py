# mexc_ws_copier.py
# WebSocket-логгер действий мастера + копирование ордеров на второй аккаунт
# Ускоренная версия: быстрый JSON, неблокирующий лог, приоритет CREATE, лимиты параллелизма,
# антидребезг TP/SL, CANCEL state (3/4). Эндпоинты НЕ меняются (используется order.py как есть).

import asyncio
import json
import os
import time
from datetime import datetime
from decimal import Decimal
from typing import Dict, Any, Optional, Tuple
from concurrent.futures import ThreadPoolExecutor

import websockets
import order  # твой order.py рядом

# ===== FAST JSON (orjson -> fallback json) =====
try:
    import orjson  # type: ignore
except Exception:
    orjson = None  # type: ignore


def fast_loads(s: str) -> Dict[str, Any]:
    if orjson is not None:
        return orjson.loads(s)
    return json.loads(s)


def fast_dumps(obj: Any) -> str:
    if orjson is not None:
        return orjson.dumps(obj).decode("utf-8")
    return json.dumps(obj, ensure_ascii=False)


# ===== КОНФИГ =====
MASTER_WEB_TOKEN = "WEB6c4f2e7b31c61d9cfe5041fc9a2555f6a7bd23b8fab72a10f9e40a374b9962e2"
SLAVE_WEB_TOKEN = "WEBef26e8c4bfb79a834c244c867c46e571ad334f71e0bb1365ccf9ff7116363c2a"

WS_URL = "wss://contract.mexc.com/edge"
LOG_FILE = "mexc_master_actions.txt"

DEBUG = os.getenv("DEBUG_WS", "0") == "1"  # если 1 — пишем body в лог

# Пулы (CREATE отделяем от остального, чтобы вход не ждал TP/SL/Cancel)
EXEC_CREATE = ThreadPoolExecutor(max_workers=int(os.getenv("CREATE_WORKERS", "8")))
EXEC_MISC = ThreadPoolExecutor(max_workers=int(os.getenv("MISC_WORKERS", "8")))

# Ограничители (чтобы не плодить бесконечные задачи)
CREATE_SEM = asyncio.Semaphore(int(os.getenv("CREATE_INFLIGHT", "32")))
MISC_SEM = asyncio.Semaphore(int(os.getenv("MISC_INFLIGHT", "64")))


# ===== ГЛОБАЛЬНОЕ СОСТОЯНИЕ =====
seen_orders: Dict[str, Dict[str, Any]] = {}  # master orderId -> last snapshot
master_to_slave: Dict[str, Dict[str, Any]] = {}  # master orderId -> {slave_order_id, symbol}
last_slave_tpsl: Dict[str, Tuple[Optional[float], Optional[float]]] = {}  # master orderId -> (sl,tp)
start_ms: int = 0

# async logger
log_q: "asyncio.Queue[str]" = asyncio.Queue(maxsize=int(os.getenv("LOG_QUEUE", "2000")))


# ===== УТИЛИТЫ =====
def now_ms() -> int:
    return int(time.time() * 1000)


def ts_local() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def fmt_ymdhms(ms: int) -> str:
    if not ms:
        return "-"
    return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M:%S")


async def log_writer() -> None:
    """Единственный writer, чтобы лог не блокировал WS/копирование."""
    while True:
        line = await log_q.get()
        try:
            print(line, flush=True)
        except Exception:
            pass
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass
        finally:
            log_q.task_done()


def append_log(text: str) -> None:
    """Неблокирующее логирование (если очередь переполнена — теряем лог, но не скорость)."""
    try:
        log_q.put_nowait(text)
    except asyncio.QueueFull:
        pass


def side_code_to_label(side: int) -> Optional[str]:
    # SIDE_MAP в order.py: {"LONG_OPEN": 1, "SHORT_OPEN": 3, "SHORT_CLOSE": 2, "LONG_CLOSE": 4}
    if side == 1:
        return "LONG_OPEN"
    if side == 3:
        return "SHORT_OPEN"
    if side == 2:
        return "SHORT_CLOSE"
    if side == 4:
        return "LONG_CLOSE"
    return None


def side_code_to_str(side: int) -> str:
    mapping = {1: "LONG_OPEN", 2: "SHORT_CLOSE", 3: "SHORT_OPEN", 4: "LONG_CLOSE"}
    return mapping.get(side, str(side))


def _normalize_price_for_tpsl(v):
    """
    Преобразуем значение цены TP/SL:
    - None, '', некорректное → None
    - 0 или <0 → None (считаем, что TP/SL нет)
    - положительное число → float
    """
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f <= 0:
        return None
    return f


def order_type_from_data(d: Dict[str, Any]) -> int:
    v = d.get("orderType", d.get("type", 0))
    try:
        return int(v)
    except Exception:
        return 0


def should_skip_by_time(d: Dict[str, Any]) -> bool:
    """
    Отсекаем ордера, которые полностью произошли до запуска (и createTime, и updateTime <= start_ms).
    """
    global start_ms
    try:
        ctime = int(d.get("createTime") or 0)
        utime = int(d.get("updateTime") or 0)
    except Exception:
        return False

    if ctime and utime:
        return ctime <= start_ms and utime <= start_ms
    if ctime:
        return ctime <= start_ms
    if utime:
        return utime <= start_ms
    return False


def extract_changes(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, tuple]:
    keys = ("state", "dealVol", "price", "vol", "takeProfitPrice", "stopLossPrice")
    out: Dict[str, tuple] = {}
    for k in keys:
        if old.get(k) != new.get(k):
            out[k] = (old.get(k), new.get(k))
    return out


async def run_create(fn, *args, **kwargs):
    loop = asyncio.get_running_loop()
    async with CREATE_SEM:
        return await loop.run_in_executor(EXEC_CREATE, lambda: fn(*args, **kwargs))


async def run_misc(fn, *args, **kwargs):
    loop = asyncio.get_running_loop()
    async with MISC_SEM:
        return await loop.run_in_executor(EXEC_MISC, lambda: fn(*args, **kwargs))


# ===== КОПИРОВАНИЕ НА ВТОРОЙ АКК =====
async def copy_order_to_slave(data: Dict[str, Any]) -> None:
    """
    Создаём зеркальный ордер на SLAVE_WEB_TOKEN.
    Копируем только category=1 (обычные ордера).
    """
    oid = str(data.get("orderId") or "")
    if not oid:
        return

    if oid in master_to_slave:
        return  # уже копировали

    symbol = str(data.get("symbol") or "")
    if not symbol:
        return

    # side
    side_raw = data.get("side")
    try:
        side_code = int(side_raw)
    except Exception:
        append_log(f"[{ts_local()}] [COPY][SKIP] bad side={side_raw} for master={oid}")
        return

    side_label = side_code_to_label(side_code)
    if side_label is None:
        append_log(f"[{ts_local()}] [COPY][SKIP] unsupported side={side_code} for master={oid}")
        return

    otype = order_type_from_data(data)
    category = int(data.get("category") or 0)
    vol = int(data.get("vol") or 0)
    leverage = int(data.get("leverage") or 1)

    if category != 1:
        append_log(f"[{ts_local()}] [COPY][SKIP] category={category} not normal for master={oid}")
        return
    if vol <= 0:
        append_log(f"[{ts_local()}] [COPY][SKIP] vol<=0 for master={oid}")
        return

    # externalOid для слейва
    slave_ext_oid = f"copy_{oid}"

    tp_raw = data.get("takeProfitPrice")
    sl_raw = data.get("stopLossPrice")
    tp_dec = Decimal(str(tp_raw)) if tp_raw not in (None, 0, "0") else None
    sl_dec = Decimal(str(sl_raw)) if sl_raw not in (None, 0, "0") else None

    try:
        if otype == 1:  # LIMIT
            price_raw = data.get("price") or data.get("dealAvgPrice")
            if not price_raw:
                append_log(f"[{ts_local()}] [COPY][SKIP] no price for LIMIT master={oid}")
                return
            px = Decimal(str(price_raw))

            # CREATE — только через приоритетный пул
            resp = await run_create(
                order.place_limit_with_tpsl,
                SLAVE_WEB_TOKEN,
                symbol,
                side_label,
                px,
                vol,
                leverage,
                tp_dec,
                sl_dec,
                slave_ext_oid,
            )

        elif otype in (2, 5):  # MARKET
            resp = await run_create(
                order.place_market,
                SLAVE_WEB_TOKEN,
                symbol,
                side_code,
                vol,
                slave_ext_oid,
            )
        else:
            append_log(f"[{ts_local()}] [COPY][SKIP] unsupported orderType={otype} for master={oid}")
            return
    except Exception as e:
        append_log(f"[{ts_local()}] [COPY][ERROR] place slave for master={oid}: {e}")
        return

    ok = bool(resp.get("success", False))
    data_resp = resp.get("data") or {}
    slave_oid = str(data_resp.get("orderId") or data_resp.get("id") or data_resp.get("order_id") or "")

    append_log(f"[{ts_local()}] [COPY][RESP] master={oid} -> slave={slave_oid} ok={ok}")
    if DEBUG:
        append_log(f"[{ts_local()}] [COPY][RESP_BODY] {fast_dumps(resp)}")

    if slave_oid:
        master_to_slave[oid] = {"slave_order_id": slave_oid, "symbol": symbol}


async def handle_cancel_on_slave(master_oid: str, data: Dict[str, Any]) -> None:
    info = master_to_slave.get(master_oid)
    if not info:
        return

    slave_oid = info.get("slave_order_id")
    symbol = info.get("symbol")
    if not slave_oid:
        append_log(f"[{ts_local()}] [COPY][CANCEL][SKIP] no slave_order_id for master={master_oid}")
        return

    try:
        resp = await run_misc(order.cancel_orders_by_ids, SLAVE_WEB_TOKEN, [slave_oid])
        append_log(
            f"[{ts_local()}] [COPY][CANCEL] master={master_oid} slave_id={slave_oid} symbol={symbol}"
        )
        if DEBUG:
            append_log(f"[{ts_local()}] [COPY][CANCEL_BODY] {fast_dumps(resp)}")
    except Exception as e:
        append_log(f"[{ts_local()}] [COPY][CANCEL][ERROR] master={master_oid}: {e}")


async def sync_tpsl_on_slave(master_oid: str, new_data: Dict[str, Any]) -> None:
    info = master_to_slave.get(master_oid)
    if not info:
        return

    slave_oid = info.get("slave_order_id")
    if not slave_oid:
        append_log(f"[{ts_local()}] [COPY][TPSL][SKIP] no slave_order_id for master={master_oid}")
        return

    sl = _normalize_price_for_tpsl(new_data.get("stopLossPrice"))
    tp = _normalize_price_for_tpsl(new_data.get("takeProfitPrice"))

    # антидребезг
    last = last_slave_tpsl.get(master_oid)
    cur = (sl, tp)
    if last == cur:
        return
    last_slave_tpsl[master_oid] = cur

    try:
        resp = await run_misc(
            order.change_tpsl_on_order,
            SLAVE_WEB_TOKEN,
            slave_oid,
            stop_loss_price=sl,
            take_profit_price=tp,
        )
        append_log(f"[{ts_local()}] [COPY][TPSL] master={master_oid} -> slave={slave_oid} SL={sl} TP={tp}")
        if DEBUG:
            append_log(f"[{ts_local()}] [COPY][TPSL_BODY] {fast_dumps(resp)}")
    except Exception as e:
        append_log(f"[{ts_local()}] [COPY][TPSL][ERROR] master={master_oid}: {e}")


# ===== WS-ЛОГИКА =====
async def ping_loop(ws: websockets.WebSocketClientProtocol) -> None:
    while True:
        await asyncio.sleep(20)
        try:
            await ws.send('{"method":"ping"}')
        except Exception:
            break


async def run_once() -> None:
    global start_ms, seen_orders, master_to_slave, last_slave_tpsl

    start_ms = now_ms()
    seen_orders = {}
    master_to_slave = {}
    last_slave_tpsl = {}

    banner = (
        "════════════════════════════════════════════════════════════════════════════════\n"
        "MEXC MASTER ACTIONS LOGGER + SLAVE COPIER (WebSocket, только события после запуска)\n"
        f"Лог: {LOG_FILE}\n"
        "════════════════════════════════════════════════════════════════════════════════"
    )
    append_log(banner)

    # прогреваем HTTP-сессию из order.py (уменьшить лаг первой заявки)
    try:
        await run_misc(order.warmup_session)
    except Exception:
        pass

    async with websockets.connect(WS_URL, ping_interval=None, close_timeout=2) as ws:
        # login по WEB token
        await ws.send(fast_dumps({"method": "login", "param": {"token": MASTER_WEB_TOKEN}}))
        asyncio.create_task(ping_loop(ws))

        while True:
            raw = await ws.recv()
            detect_ms = now_ms()

            try:
                msg = fast_loads(raw)
            except Exception:
                append_log(f"[{ts_local()}] RAW non-json: {raw}")
                continue

            ch = msg.get("channel")

            # ответы rs.*
            if ch and isinstance(ch, str) and ch.startswith("rs."):
                append_log(f"[{ts_local()}] SERVER MSG: {fast_dumps(msg)}")
                if ch == "rs.login":
                    # фильтр: только ордера
                    await ws.send(
                        fast_dumps(
                            {"method": "personal.filter", "param": {"filters": [{"filter": "order"}]}}
                        )
                    )
                continue

            if ch != "push.personal.order":
                continue

            data = msg.get("data") or {}
            if not isinstance(data, dict):
                continue

            # отсекаем хвост старых ордеров
            if should_skip_by_time(data):
                oid_init = str(data.get("orderId") or "")
                if oid_init and oid_init not in seen_orders:
                    seen_orders[oid_init] = data
                continue

            oid = str(data.get("orderId") or "")
            if not oid:
                continue

            prev = seen_orders.get(oid)
            event_type = "ORDER_NEW" if prev is None else "ORDER_CHANGED"
            seen_orders[oid] = data

            # быстро вычисляем изменения (нужно для TP/SL)
            changes = extract_changes(prev, data) if prev is not None else {}

            # ====== СНАЧАЛА ДЕЙСТВИЯ (не блокируемся логами) ======
            if event_type == "ORDER_NEW":
                asyncio.create_task(copy_order_to_slave(data))

            if event_type == "ORDER_CHANGED" and ("stopLossPrice" in changes or "takeProfitPrice" in changes):
                asyncio.create_task(sync_tpsl_on_slave(oid, data))

            # отмена мастера -> отмена слейва (варианты 3/4)
            try:
                state = int(data.get("state") or 0)
            except Exception:
                state = 0
            if state in (3, 4):
                asyncio.create_task(handle_cancel_on_slave(oid, data))

            # ====== ЛОГ (после постановки задач) ======
            symbol = data.get("symbol")
            side_raw = data.get("side")
            try:
                side_code = int(side_raw)
            except Exception:
                side_code = -1

            otype = order_type_from_data(data)
            category = int(data.get("category") or 0)
            vol = data.get("vol")
            deal_vol = data.get("dealVol")
            price = data.get("price")
            tp = data.get("takeProfitPrice")
            sl = data.get("stopLossPrice")

            ctime_raw = data.get("createTime") or 0
            utime_raw = data.get("updateTime") or 0
            try:
                ctime_i = int(ctime_raw)
            except Exception:
                ctime_i = 0
            try:
                utime_i = int(utime_raw)
            except Exception:
                utime_i = 0

            latency_update = detect_ms - utime_i if utime_i else None
            latency_create = detect_ms - ctime_i if ctime_i else None

            ch_str = ""
            if changes:
                ch_str = " | CHANGES: " + ", ".join(f"{k}: {old}->{new}" for k, (old, new) in changes.items())

            line = (
                "================================================================================\n"
                f"[{ts_local()}] {event_type} | orderId={oid} | symbol={symbol} | "
                f"side={side_code}({side_code_to_str(side_code)}) | "
                f"type={otype} | category={category} | state={state} | "
                f"price={price} | vol={vol} | dealVol={deal_vol} | "
                f"TP={tp} | SL={sl} | "
                f"createTime={fmt_ymdhms(ctime_i)} | updateTime={fmt_ymdhms(utime_i)} | "
                f"latency_update_ms={latency_update} | latency_create_ms={latency_create}"
                f"{ch_str}"
            )
            append_log(line)
            if DEBUG:
                append_log(f"[{ts_local()}] DATA: {fast_dumps(data)}")


async def main_loop() -> None:
    # запускаем writer логов
    asyncio.create_task(log_writer())

    while True:
        try:
            await run_once()
        except Exception as e:
            append_log(f"[{ts_local()}] WS error: {e}, reconnect in 3s...")
            await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(main_loop())
