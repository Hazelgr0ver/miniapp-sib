"""
Интеграционные тесты Ingress + связка с фронтом (Vite proxy).

Запускаем тестик:
    python -m pytest tests/test_ingress.py -v

Требования перед запуском:
    1. Ingress запущен:  uvicorn src.backend.ingress.app.main:app --port 8000
    2. Vite запущен:     npm run dev   (займёт порт 5173 или 5174)

Переменные окружения пока локальные сервера:
    INGRESS_URL  — по умолчанию http://localhost:8000
    VITE_URL     — по умолчанию http://localhost:5174
"""

import os
import time

import pytest
import requests

# ---------------------------------------------------------------------------
# Настройки
# ---------------------------------------------------------------------------

INGRESS = os.getenv("INGRESS_URL", "http://localhost:8000")
VITE    = os.getenv("VITE_URL",    "http://localhost:5174")

TIMEOUT = 5  # секунд на каждый запрос


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------


def _vite_running() -> bool:
    """Проверяет доступность Vite dev-сервера."""
    try:
        requests.get(VITE, timeout=2)
        return True
    except requests.exceptions.ConnectionError:
        return False


def login(user_id: str = "test_user", password: str = "pass123", base: str = INGRESS) -> str:
    """Логинимся и возвращаем JWT токен."""
    r = requests.post(
        f"{base}/auth/login",
        json={"user_id": user_id, "password": password},
        timeout=TIMEOUT,
    )
    assert r.status_code == 200, f"login failed: {r.text}"
    token = r.json().get("token")
    assert token, "поле token отсутствует в ответе"
    return token


def auth_headers(token: str, session_id: str = "test-session") -> dict:
    """Формирует заголовки авторизации для запросов."""
    return {
        "Authorization": f"Bearer {token}",
        "X-Session-Id": session_id,
    }


# ---------------------------------------------------------------------------
# 1. Базовая доступность
# ---------------------------------------------------------------------------

class TestHealth:

    def test_ingress_health(self):
        """Ingress должен отвечать {"status": "ok"} на /health."""
        r = requests.get(f"{INGRESS}/health", timeout=TIMEOUT)
        assert r.status_code == 200
        assert r.json() == {"status": "ok"}

    def test_ingress_docs_available(self):
        """Swagger UI должен быть доступен (чтобы можно было тестировать руками)."""
        r = requests.get(f"{INGRESS}/docs", timeout=TIMEOUT)
        assert r.status_code == 200
        assert "swagger" in r.text.lower()

    def test_ingress_root_returns_404(self):
        """Корень / не определён у Ingress — это нормально, не SPA."""
        r = requests.get(f"{INGRESS}/", timeout=TIMEOUT)
        assert r.status_code == 404

    def test_vite_serves_frontend(self):
        """Vite dev-сервер должен отдавать HTML фронтенда."""
        pytest.importorskip  # просто используем skip внутри теста
        if not _vite_running():
            pytest.skip("Vite не запущен (npm run dev)")
        r = requests.get(f"{VITE}/", timeout=TIMEOUT)
        assert r.status_code == 200
        assert "<div id=" in r.text or "<!DOCTYPE html>" in r.text.upper()


# ---------------------------------------------------------------------------
# 2. Авторизация
# ---------------------------------------------------------------------------

class TestAuth:

    def test_login_success(self):
        """POST /auth/login с валидными данными → 200 + token + user_id."""
        r = requests.post(
            f"{INGRESS}/auth/login",
            json={"user_id": "alice", "password": "password123"},
            timeout=TIMEOUT,
        )
        assert r.status_code == 200
        body = r.json()
        assert "token" in body,   "нет поля token"
        assert "user_id" in body, "нет поля user_id"
        assert body["user_id"] == "alice"

    def test_login_empty_user_id(self):
        """Пустой user_id → 422 Unprocessable Entity."""
        r = requests.post(
            f"{INGRESS}/auth/login",
            json={"user_id": "", "password": "pass"},
            timeout=TIMEOUT,
        )
        assert r.status_code in (401, 422), f"ожидался 401/422, получили {r.status_code}"

    def test_login_short_password(self):
        """Пароль < 4 символов → 422 (валидация Pydantic)."""
        r = requests.post(
            f"{INGRESS}/auth/login",
            json={"user_id": "bob", "password": "123"},
            timeout=TIMEOUT,
        )
        assert r.status_code == 422

    def test_login_missing_fields(self):
        """Отсутствие полей в теле → 422."""
        r = requests.post(
            f"{INGRESS}/auth/login",
            json={},
            timeout=TIMEOUT,
        )
        assert r.status_code == 422

    def test_token_is_valid_jwt(self):
        """Токен должен быть JWT формата (три части через точку)."""
        token = login()
        parts = token.split(".")
        assert len(parts) == 3, f"не похоже на JWT: {token[:50]}"


# ---------------------------------------------------------------------------
# 3. HTTP события
# ---------------------------------------------------------------------------

class TestHttpEvents:

    def test_publish_http_event_success(self):
        """Авторизованный запрос с валидным payload → 202 + event_id."""
        token = login()
        r = requests.post(
            f"{INGRESS}/api/events/http",
            json={
                "event_type": "user_action",
                "route": "/api/order/create",
                "method": "POST",
                "payload": {"symbol": "BTCUSDT", "qty": 0.1},
            },
            headers=auth_headers(token),
            timeout=TIMEOUT,
        )
        assert r.status_code == 202, f"ожидался 202, получили {r.status_code}: {r.text}"
        body = r.json()
        assert "event_id" in body,  "нет поля event_id"
        assert "trace_id" in body,  "нет поля trace_id"
        assert "stream"   in body,  "нет поля stream"
        assert "status"   in body,  "нет поля status"
        assert body["stream"] == "{incoming}:http"
        assert body["status"] in ("dry_run", "queued")

    def test_publish_http_event_each_has_unique_id(self):
        """Каждое событие должно получать уникальный event_id."""
        token = login()
        headers = auth_headers(token)
        payload = {"event_type": "user_action", "route": "/x", "method": "GET", "payload": {}}
        ids = {
            requests.post(f"{INGRESS}/api/events/http", json=payload, headers=headers, timeout=TIMEOUT).json()["event_id"]
            for _ in range(5)
        }
        assert len(ids) == 5, f"event_id не уникальны: {ids}"

    def test_publish_http_event_no_token(self):
        """Запрос без токена → 401."""
        r = requests.post(
            f"{INGRESS}/api/events/http",
            json={"event_type": "user_action", "route": "/x", "method": "GET", "payload": {}},
            timeout=TIMEOUT,
        )
        assert r.status_code == 401

    def test_publish_http_event_bad_token(self):
        """Невалидный токен → 401."""
        r = requests.post(
            f"{INGRESS}/api/events/http",
            json={"event_type": "user_action", "route": "/x", "method": "GET", "payload": {}},
            headers={"Authorization": "Bearer this.is.garbage"},
            timeout=TIMEOUT,
        )
        assert r.status_code == 401

    def test_publish_http_event_invalid_method(self):
        """Недопустимый HTTP метод → 422."""
        token = login()
        r = requests.post(
            f"{INGRESS}/api/events/http",
            json={"event_type": "user_action", "route": "/x", "method": "CONNECT", "payload": {}},
            headers=auth_headers(token),
            timeout=TIMEOUT,
        )
        assert r.status_code == 422


# ---------------------------------------------------------------------------
# 4. Rate limiter
# ---------------------------------------------------------------------------

class TestRateLimit:

    def test_rate_limit_blocks_after_limit(self):
        """
        После 60 запросов подряд от одного user_id (в 60-секундном окне)
        61-й должен вернуть 429.
        Используем Session чтобы не тратить время на TCP handshake каждый раз.
        """
        token = login(user_id="ratelimit_test_user")
        headers = auth_headers(token)
        payload = {"event_type": "user_action", "route": "/x", "method": "GET", "payload": {}}

        with requests.Session() as s:
            s.headers.update(headers)

            # Отправляем ровно 60 запросов — все должны быть 202
            for i in range(60):
                r = s.post(f"{INGRESS}/api/events/http", json=payload, timeout=TIMEOUT)
                assert r.status_code == 202, f"запрос {i+1}/60 неожиданно упал: {r.status_code}"

            # 61-й должен быть 429
            r = s.post(f"{INGRESS}/api/events/http", json=payload, timeout=TIMEOUT)
            assert r.status_code == 429, f"ожидался 429 Too Many Requests, получили {r.status_code}"
            assert "Retry-After" in r.headers, "нет заголовка Retry-After в 429 ответе"


# ---------------------------------------------------------------------------
# 4. WS события (фронт через WebSocket → Ingress → {incoming}:ws)
# MEXC listener пишет в Redis напрямую и этот эндпоинт не использует
# ---------------------------------------------------------------------------

class TestWsEvents:

    def test_publish_ws_event_success(self):
        """WS событие с фронта → 202 + stream {incoming}:ws."""
        token = login()
        r = requests.post(
            f"{INGRESS}/api/events/ws",
            json={
                "signal": "action",
                "connection_id": "conn-abc123",
                "payload": {"action": "subscribe_trades", "symbol": "ETHUSDT"},
            },
            headers=auth_headers(token),
            timeout=TIMEOUT,
        )
        assert r.status_code == 202
        body = r.json()
        assert body["stream"] == "{incoming}:ws"
        assert "event_id" in body

    def test_publish_ws_event_invalid_signal(self):
        """Неизвестный тип сигнала → 422."""
        token = login()
        r = requests.post(
            f"{INGRESS}/api/events/ws",
            json={"signal": "unknown_signal", "connection_id": "conn-1", "payload": {}},
            headers=auth_headers(token),
            timeout=TIMEOUT,
        )
        assert r.status_code == 422

    def test_publish_ws_event_no_token(self):
        """Запрос без токена → 401."""
        r = requests.post(
            f"{INGRESS}/api/events/ws",
            json={"signal": "ping", "connection_id": "conn-1", "payload": {}},
            timeout=TIMEOUT,
        )
        assert r.status_code == 401


# ---------------------------------------------------------------------------
# 5. Vite proxy → Ingress (проверяем связку фронт + ingress)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not _vite_running(), reason="Vite не запущен (npm run dev)")
class TestViteProxy:

    def test_proxy_health(self):
        """Vite проксирует /health на Ingress."""
        r = requests.get(f"{VITE}/health", timeout=TIMEOUT)
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

    def test_proxy_login(self):
        """Vite проксирует POST /auth/login на Ingress."""
        r = requests.post(
            f"{VITE}/auth/login",
            json={"user_id": "proxy_user", "password": "pass123"},
            timeout=TIMEOUT,
        )
        assert r.status_code == 200
        assert "token" in r.json()

    def test_proxy_full_flow(self):
        """
        Полный флоу фронт → Ingress через Vite proxy:
        1. Логин → получаем JWT
        2. Отправляем событие с JWT
        3. Получаем event_id
        """
        # Шаг 1: логин через proxy
        token = login(base=VITE)

        # Шаг 2: отправляем событие через proxy
        r = requests.post(
            f"{VITE}/api/events/http",
            json={
                "event_type": "user_action",
                "route": "/api/dashboard/load",
                "method": "GET",
                "payload": {},
            },
            headers=auth_headers(token, session_id="vite-proxy-session"),
            timeout=TIMEOUT,
        )
        assert r.status_code == 202, f"событие через proxy не прошло: {r.text}"

        # Шаг 3: проверяем структуру ответа
        body = r.json()
        assert body["stream"] == "{incoming}:http"
        assert len(body["event_id"]) == 36, "event_id должен быть UUID"

    def test_proxy_unauthorized_blocked(self):
        """Запрос через Vite без токена → 401 от Ingress."""
        r = requests.post(
            f"{VITE}/api/events/http",
            json={"event_type": "user_action", "route": "/x", "method": "GET", "payload": {}},
            timeout=TIMEOUT,
        )
        assert r.status_code == 401
