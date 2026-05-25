"""
Настройки Consumer из переменных окружения.

Читаем .env один раз при импорте — до создания Redis-клиента.
"""

import os
import socket

from dotenv import load_dotenv

load_dotenv()

# ---- Redis ----------------------------------------------------------------
REDIS_NODES    = os.getenv("REDIS_NODES",    "127.0.0.1:6381,127.0.0.1:6382,127.0.0.1:6383")
REDIS_PASSWORD = os.getenv("REDIS_PASSWORD", "")

# ---- Streams ---------------------------------------------------------------
STREAM_HTTP  = os.getenv("STREAM_HTTP_INCOMING", "{incoming}:http")
STREAM_WS    = os.getenv("STREAM_WS_INCOMING",   "{incoming}:ws")
STREAM_AUTH  = os.getenv("STREAM_AUTH",          "{incoming}:auth")
STREAM_QUERY = os.getenv("STREAM_QUERY",         "{incoming}:query")
DLQ_STREAM   = os.getenv("DLQ_STREAM",           "{dlq}:events")

# ---- Consumer Group (TZ 4.1) -----------------------------------------------
CONSUMER_GROUP = os.getenv("CONSUMER_GROUP", "consumer-grp")
# Уникальное имя потребителя: hostname + PID гарантируют отсутствие коллизий
CONSUMER_NAME  = os.getenv(
    "CONSUMER_NAME",
    f"consumer-{socket.gethostname()}-{os.getpid()}",
)

# ---- Поведение чтения ------------------------------------------------------
BLOCK_MS = int(os.getenv("BLOCK_MS", "5000"))   # XREADGROUP BLOCK timeout (мс)
MAX_MESSAGES = int(os.getenv("MAX_MESSAGES", "10"))  # сообщений за один XREADGROUP

# ---- Идемпотентность (TZ 4.2) ----------------------------------------------
IDEMPOTENCY_TTL = int(os.getenv("IDEMPOTENCY_TTL", "86400"))  # 24 часа

# ---- Retry / DLQ (TZ 4.3) --------------------------------------------------
MAX_RETRIES         = int(os.getenv("MAX_RETRIES",          "3"))
RETRY_KEY_TTL       = int(os.getenv("RETRY_KEY_TTL",        "3600"))   # TTL счётчика retry (1 ч)
PENDING_CHECK_SEC   = int(os.getenv("PENDING_CHECK_SEC",    "30"))     # интервал проверки зависших
PENDING_MIN_IDLE_MS = int(os.getenv("PENDING_MIN_IDLE_MS",  "30000"))  # зависшим считается >30 с
