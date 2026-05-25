from __future__ import annotations
from dataclasses import dataclass
from typing import Dict, Literal, Optional, Tuple

Direction = Literal["LONG", "SHORT"]

@dataclass
class PositionState:
    qty: float = 0.0
    avg_entry: float = 0.0

class PnLLedger:
    """
    Считает realized PnL по сделкам (fills) с учетом частичных закрытий.
    Леверидж НЕ меняет PnL, но влияет на ROI (если хочешь).
    """
    def __init__(self):
        self.positions: Dict[Tuple[str, Direction], PositionState] = {}
        self.realized_pnl: float = 0.0
        self.fees: float = 0.0

    @staticmethod
    def _side_to_dir_and_action(side: int) -> Tuple[Direction, str]:
        # типовой маппинг MEXC/фьючи:
        # 1 open long, 4 close long, 3 open short, 2 close short
        if side == 1:
            return "LONG", "OPEN"
        if side == 4:
            return "LONG", "CLOSE"
        if side == 3:
            return "SHORT", "OPEN"
        if side == 2:
            return "SHORT", "CLOSE"
        # fallback: считаем как OPEN long
        return "LONG", "OPEN"

    def process_fill(
        self,
        symbol: str,
        side: int,
        qty: float,
        price: float,
        fee: float = 0.0,
        leverage: Optional[int] = None,
    ) -> Optional[dict]:
        """
        Возвращает dict с данными по закрытию позиции, когда qty становится 0 (иначе None).
        """
        direction, action = self._side_to_dir_and_action(side)
        key = (symbol, direction)
        pos = self.positions.get(key) or PositionState()
        self.positions[key] = pos

        self.fees += fee

        if action == "OPEN":
            # средняя цена входа (weighted average)
            new_qty = pos.qty + qty
            if new_qty > 0:
                pos.avg_entry = (pos.avg_entry * pos.qty + price * qty) / new_qty if pos.qty > 0 else price
                pos.qty = new_qty
            return None

        # CLOSE
        close_qty = min(qty, pos.qty)
        if close_qty <= 0:
            return None

        if direction == "LONG":
            pnl = (price - pos.avg_entry) * close_qty
        else:
            pnl = (pos.avg_entry - price) * close_qty

        pnl -= fee
        self.realized_pnl += pnl

        pos.qty -= close_qty
        exit_avg = price
        entry_avg = pos.avg_entry

        closed_info = None
        if pos.qty <= 1e-12:
            # позиция закрыта
            pos.qty = 0.0
            pos.avg_entry = 0.0
            roi = None
            if leverage and leverage > 0 and entry_avg > 0:
                margin = (close_qty * entry_avg) / leverage
                roi = pnl / margin if margin > 0 else None
            closed_info = {
                "symbol": symbol,
                "direction": direction,
                "qty_closed": close_qty,
                "entry_avg": entry_avg,
                "exit_avg": exit_avg,
                "realized_pnl": pnl,
                "fees": fee,
                "roi": roi,
            }

        return closed_info