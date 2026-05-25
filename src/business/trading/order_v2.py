# order.py
# FIX: proxy per request + автопочинка, если proxy передали позиционно в price_protect
#      (чтобы не править mexc_ws_copier_multi.py прямо сейчас)

import os, time, json, uuid, hashlib
from decimal import Decimal, ROUND_DOWN
from typing import Optional, Dict, Any, List, Tuple, Union
from curl_cffi import requests

try:
    import orjson  # type: ignore
except Exception:
    orjson = None  # type: ignore

MEXC_BASE = os.getenv("MEXC_FUTURES_BASE", "https://futures.mexc.com")
CA_PATH   = os.getenv("SSL_CERT_FILE", r"C:\ca\cacert.pem")

CONNECT_TIMEOUT_S = float(os.getenv("MEXC_CONNECT_TIMEOUT_S", "2"))
READ_TIMEOUT_S    = float(os.getenv("MEXC_READ_TIMEOUT_S", "7"))
TIMEOUT = (CONNECT_TIMEOUT_S, READ_TIMEOUT_S)

os.environ["NO_PROXY"] = "*"
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(_k, None)

def _verify_param():
    return CA_PATH if (isinstance(CA_PATH, str) and os.path.exists(CA_PATH)) else True

VERIFY = _verify_param()

def _new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "Connection": "keep-alive",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/127.0.0.0 Safari/537.36"
        ),
    })
    return s

SESSION = _new_session()
_SESSIONS_BY_PROXY: Dict[str, requests.Session] = {}

def _session_for(proxy: Optional[str]) -> requests.Session:
    if not proxy:
        return SESSION
    s = _SESSIONS_BY_PROXY.get(proxy)
    if s is None:
        s = _new_session()
        _SESSIONS_BY_PROXY[proxy] = s
    return s

def _proxies_param(proxy: Optional[str]):
    if not proxy:
        return None
    return {"http": proxy, "https": proxy}

def warmup_session(proxy: Optional[str] = None) -> None:
    try:
        s = _session_for(proxy)
        s.get(MEXC_BASE, timeout=TIMEOUT, verify=VERIFY, proxies=_proxies_param(proxy))
    except Exception:
        pass

def _md5(v: str) -> str:
    return hashlib.md5(v.encode("utf-8")).hexdigest()

def _dumps_compact(payload_obj: Any) -> str:
    if orjson is not None:
        return orjson.dumps(payload_obj).decode("utf-8")
    return json.dumps(payload_obj, separators=(",", ":"), ensure_ascii=False)

def _mexc_sign(web_key: str, payload_obj: Any) -> Tuple[str, str, str]:
    ts = str(int(time.time() * 1000))
    body = _dumps_compact(payload_obj)
    g = _md5(web_key + ts)[7:]
    sign = _md5(ts + body + g)
    return ts, sign, body

BASE_HDRS = {"Content-Type": "application/json", "Connection": "keep-alive"}

def _headers(web_key: str, ts: str, sign: str) -> Dict[str, str]:
    h = dict(BASE_HDRS)
    h["x-mxc-sign"] = sign
    h["x-mxc-nonce"] = ts
    h["Authorization"] = web_key
    return h

def _post(url: str, headers: Dict[str, str], body: str, proxy: Optional[str] = None) -> Dict[str, Any]:
    s = _session_for(proxy)
    r = s.post(url, headers=headers, data=body, timeout=TIMEOUT, verify=VERIFY, proxies=_proxies_param(proxy))
    try:
        return r.json()
    except Exception:
        return {"success": False, "status": getattr(r, "status_code", None), "text": getattr(r, "text", "")}

def _get(url: str, headers: Optional[Dict[str, str]] = None, proxy: Optional[str] = None) -> Dict[str, Any]:
    s = _session_for(proxy)
    r = s.get(url, headers=headers or {}, timeout=TIMEOUT, verify=VERIFY, proxies=_proxies_param(proxy))
    try:
        return r.json()
    except Exception:
        return {"success": False, "status": getattr(r, "status_code", None), "text": getattr(r, "text", "")}

def get_contract_detail(symbol: str, proxy: Optional[str] = None) -> Optional[Dict[str, Any]]:
    url = f"{MEXC_BASE}/api/v1/contract/detail?symbol={symbol}"
    try:
        j = _get(url, proxy=proxy)
        if j.get("success") and j.get("data"):
            d = j["data"]
            return {
                "contractSize": Decimal(str(d["contractSize"])),
                "minVol": int(d["minVol"]),
                "priceScale": int(d["priceScale"]),
            }
    except Exception:
        pass
    return None

def round_price(px: float, price_scale: int) -> Decimal:
    q = Decimal(10) ** (-price_scale)
    return Decimal(str(px)).quantize(q, rounding=ROUND_DOWN)

def round_vol(vol: Decimal, min_vol: int) -> int:
    return max(int(vol), int(min_vol))

def vol_for_notional(target_usdt: float, price: float, contract_size: Decimal, min_vol: int) -> int:
    if price <= 0 or contract_size <= 0:
        return min_vol
    v = Decimal(str(target_usdt)) / (Decimal(str(price)) * contract_size)
    return round_vol(v, min_vol)

CREATE_URL = f"{MEXC_BASE}/api/v1/private/order/create"
CANCEL_URL = f"{MEXC_BASE}/api/v1/private/order/cancel"
CANCEL_EXT = f"{MEXC_BASE}/api/v1/private/order/cancel_by_external_oid"
STOPORDER_CHANGE_PRICE_URL = f"{MEXC_BASE}/api/v1/private/stoporder/change_price"
SET_LEVERAGE_URL = f"{MEXC_BASE}/api/v1/private/position/change_leverage"
OPEN_POSITIONS_URL = f"{MEXC_BASE}/api/v1/private/position/open_positions"
STOPORDER_LIST_ORDERS_URL = f"{MEXC_BASE}/api/v1/private/stoporder/list/orders"

GET_ORDER_URL        = f"{MEXC_BASE}/api/v1/private/order/get"
GET_ORDER_DEALS_URL  = f"{MEXC_BASE}/api/v1/private/order/deal_details"
PLANORDER_DETAIL_URL = f"{MEXC_BASE}/api/v1/private/planorder/detail"

SIDE_MAP = {"LONG_OPEN": 1, "SHORT_OPEN": 3, "SHORT_CLOSE": 2, "LONG_CLOSE": 4}

def _dec_to_str(d: Decimal) -> str:
    return format(d, "f")

def _fix_proxy_misplaced(price_protect: Union[int, str, None], proxy: Optional[str]) -> Tuple[int, Optional[str]]:
    """
    Если копир передал proxy позиционно туда, где price_protect:
    price_protect = "http://user:pass@ip:port" -> это proxy.
    """
    if isinstance(price_protect, str) and (price_protect.startswith("http://") or price_protect.startswith("https://") or price_protect.startswith("socks5://")):
        # proxy прилетел в price_protect
        if not proxy:
            proxy = price_protect
        price_protect = 0

    if price_protect is None:
        return 0, proxy

    # нормальный case
    try:
        return int(price_protect), proxy
    except Exception:
        # если что-то странное — не падаем
        return 0, proxy

def place_limit_with_tpsl(
    web_key: str,
    symbol: str,
    side_open: str,
    price: Decimal,
    vol: int,
    leverage: int,
    tp_price: Optional[Decimal] = None,
    sl_price: Optional[Decimal] = None,
    external_oid: Optional[str] = None,
    price_protect: Union[int, str, None] = 0,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """
    LIMIT ордер.
    ВАЖНО: даже если proxy по ошибке передали позиционно в price_protect — мы починим.
    """
    if external_oid is None:
        external_oid = uuid.uuid4().hex

    price_protect_i, proxy = _fix_proxy_misplaced(price_protect, proxy)

    obj: Dict[str, Any] = {
        "symbol": str(symbol),
        "side": int(SIDE_MAP[side_open]),
        "openType": 1,
        "type": 1,  # int
        "vol": int(vol),
        "leverage": int(leverage),
        "price": _dec_to_str(price),  # str
        "priceProtect": int(price_protect_i),
        "externalOid": str(external_oid),
    }
    if tp_price is not None:
        obj["takeProfitPrice"] = _dec_to_str(tp_price)
    if sl_price is not None:
        obj["stopLossPrice"] = _dec_to_str(sl_price)

    ts, sign, body = _mexc_sign(web_key, obj)
    hdrs = _headers(web_key, ts, sign)
    return _post(CREATE_URL, hdrs, body, proxy=proxy)

def place_market(
    web_key: str,
    symbol: str,
    side_code: int,
    vol: int,
    external_oid: Optional[str] = None,
    proxy: Optional[str] = None,
    market_type: int = 2,
    leverage: Optional[int] = None,
) -> Dict[str, Any]:
    if external_oid is None:
        external_oid = uuid.uuid4().hex

    try:
        req_type = int(market_type)
    except Exception:
        req_type = 2
    if req_type not in (2, 5):
        req_type = 2

    obj: Dict[str, Any] = {
        "symbol": str(symbol),
        "side": int(side_code),
        "openType": 1,
        "type": req_type,
        "vol": int(vol),
        "externalOid": str(external_oid),
    }
    if leverage is not None:
        try:
            lev = int(leverage)
            if lev > 0:
                obj["leverage"] = lev
        except Exception:
            pass
    ts, sign, body = _mexc_sign(web_key, obj)
    hdrs = _headers(web_key, ts, sign)
    return _post(CREATE_URL, hdrs, body, proxy=proxy)

def set_leverage(
    web_key: str,
    symbol: str,
    leverage: int,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    """Установка плеча для символа."""
    payload: Dict[str, Any] = {
        "symbol": str(symbol),
        "leverage": int(leverage),
        "openType": 1,
    }
    ts, sign, body = _mexc_sign(web_key, payload)
    hdrs = _headers(web_key, ts, sign)
    return _post(SET_LEVERAGE_URL, hdrs, body, proxy=proxy)


def cancel_orders_by_ids(web_key: str, order_ids: List[str], proxy: Optional[str] = None) -> Dict[str, Any]:
    ts, sign, body = _mexc_sign(web_key, [str(x) for x in order_ids])
    hdrs = _headers(web_key, ts, sign)
    return _post(CANCEL_URL, hdrs, body, proxy=proxy)

def cancel_by_external_oid(web_key: str, symbol: str, external_oid: str, proxy: Optional[str] = None) -> Dict[str, Any]:
    payload = {"symbol": str(symbol), "externalOid": str(external_oid)}
    ts, sign, body = _mexc_sign(web_key, payload)
    hdrs = _headers(web_key, ts, sign)
    return _post(CANCEL_EXT, hdrs, body, proxy=proxy)

def change_tpsl_on_order(
    web_key: str,
    order_id: str,
    stop_loss_price: Optional[float] = None,
    take_profit_price: Optional[float] = None,
    loss_trend: int = 1,
    profit_trend: int = 1,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "orderId": int(order_id),
        "lossTrend": int(loss_trend),
        "profitTrend": int(profit_trend),
    }

    if stop_loss_price is not None:
        payload["stopLossPrice"] = float(stop_loss_price)
    if take_profit_price is not None:
        payload["takeProfitPrice"] = float(take_profit_price)

    if "stopLossPrice" not in payload and "takeProfitPrice" not in payload:
        payload["stopLossPrice"] = 0
        payload["takeProfitPrice"] = 0

    ts, sign, body = _mexc_sign(web_key, payload)
    hdrs = _headers(web_key, ts, sign)
    return _post(STOPORDER_CHANGE_PRICE_URL, hdrs, body, proxy=proxy)

def _get_signed(web_key: str, url: str, proxy: Optional[str] = None) -> Dict[str, Any]:
    """GET-запрос с подписью MEXC (body пустая строка)."""
    ts = str(int(time.time() * 1000))
    g = _md5(web_key + ts)[7:]
    sign = _md5(ts + "" + g)
    hdrs = _headers(web_key, ts, sign)
    return _get(url, headers=hdrs, proxy=proxy)


def get_order_status(web_key: str, order_id: str, proxy: Optional[str] = None) -> Dict[str, Any]:
    return _get_signed(web_key, f"{GET_ORDER_URL}/{order_id}", proxy=proxy)

def get_order_deals(web_key: str, order_id: str, proxy: Optional[str] = None) -> Dict[str, Any]:
    return _get_signed(web_key, f"{GET_ORDER_DEALS_URL}/{order_id}", proxy=proxy)

def get_open_positions(web_key: str, symbol: Optional[str] = None, proxy: Optional[str] = None) -> Dict[str, Any]:
    url = OPEN_POSITIONS_URL
    if symbol:
        url = f"{url}?symbol={symbol}"
    return _get_signed(web_key, url, proxy=proxy)

def get_stop_orders(web_key: str, symbol: Optional[str] = None, proxy: Optional[str] = None) -> Dict[str, Any]:
    url = STOPORDER_LIST_ORDERS_URL
    if symbol:
        url = f"{url}?symbol={symbol}"
    return _get_signed(web_key, url, proxy=proxy)

def get_plan_order_status(
    web_key: str,
    symbol: str,
    order_id: Optional[str] = None,
    external_oid: Optional[str] = None,
    proxy: Optional[str] = None,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"symbol": str(symbol)}
    if order_id:
        payload["orderId"] = str(order_id)
    if external_oid:
        payload["externalOid"] = str(external_oid)

    ts, sign, body = _mexc_sign(web_key, payload)
    hdrs = _headers(web_key, ts, sign)
    return _post(PLANORDER_DETAIL_URL, hdrs, body, proxy=proxy)

def interpret_order_state(resp: Dict[str, Any]) -> str:
    if not isinstance(resp, dict) or not resp.get("success", False):
        return "unknown"

    data = resp.get("data")
    if isinstance(data, list) and data:
        data = data[0]

    state = str(data.get("state", data.get("status", "")))
    deal_vol = float(data.get("dealVol", data.get("dealVolume", 0)) or 0)
    vol = float(data.get("vol", data.get("volume", 0)) or 0)

    if state in ("working", "1", "0"):
        if vol > 0 and 0 < deal_vol < vol:
            return "part_filled"
        return "working"
    if state in ("2", "filled", "success"):
        return "filled"
    if state in ("3", "cancelled", "canceled"):
        return "cancelled"
    if state in ("4", "rejected", "invalid"):
        return "rejected"

    if vol > 0 and deal_vol >= vol:
        return "filled"
    return "unknown"
