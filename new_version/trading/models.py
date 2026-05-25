from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Literal

OrderEventType = Literal["NEW", "UPDATE"]
CloseEventType = Literal["POSITION_CLOSED"]


@dataclass(frozen=True)
class Wallet:
    name: str
    token: str
    proxy: Optional[str] = None

    # Старый режим: масштабировать объем относительно мастера
    qty_scale: float = 1.0

    # Новые настройки для слейвов
    leverage: Optional[int] = None
    entry_amount_usdt: Optional[float] = None   # фиксированная сумма входа в USDT
    delay_sec: float = 0.0                      # задержка перед копированием сделки
    tp_percent: Optional[float] = None
    sl_percent: Optional[float] = None
    copy_tp_sl_from_master: bool = False

    def __post_init__(self) -> None:
        if self.qty_scale <= 0:
            raise ValueError("qty_scale must be > 0")

        if self.leverage is not None and self.leverage < 1:
            raise ValueError("leverage must be >= 1")

        if self.entry_amount_usdt is not None and self.entry_amount_usdt <= 0:
            raise ValueError("entry_amount_usdt must be > 0")

        if self.delay_sec < 0:
            raise ValueError("delay_sec must be >= 0")

        if self.tp_percent is not None and self.tp_percent <= 0:
            raise ValueError("tp_percent must be > 0")

        if self.sl_percent is not None and self.sl_percent <= 0:
            raise ValueError("sl_percent must be > 0")


@dataclass
class OrderSnapshot:
    order_id: str
    symbol: str
    side: int                    # 1/2/3/4 (как у MEXC)
    order_type: int              # 1 limit, иначе market и т.п.
    vol: float                   # исходный объем
    deal_vol: float              # исполненный объем
    price: Optional[float] = None
    deal_avg_price: Optional[float] = None
    take_profit: Optional[float] = None
    stop_loss: Optional[float] = None
    state: Optional[int] = None
    create_time_ms: Optional[int] = None
    update_time_ms: Optional[int] = None
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class OrderEvent:
    type: OrderEventType
    wallet: Wallet
    snapshot: OrderSnapshot
    changes: Dict[str, tuple] = field(default_factory=dict)  # ключ -> (old, new)


@dataclass(frozen=True)
class Fill:
    wallet: Wallet
    symbol: str
    side: int        # 1 open long, 2 close short, 3 open short, 4 close long
    qty: float
    price: float
    fee: float = 0.0
    ts_ms: Optional[int] = None
    fill_id: str = ""            # уникальный идентификатор (если есть)
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class PositionClosed:
    type: CloseEventType
    wallet: Wallet
    symbol: str
    direction: Literal["LONG", "SHORT"]
    qty_closed: float
    entry_avg: float
    exit_avg: float
    realized_pnl: float
    fees: float
    roi: Optional[float] = None  # если известен leverage