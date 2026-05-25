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

    @staticmethod
    def _calc_close_pnl(direction: Direction, entry_avg: float, exit_price: float, qty: float) -> float:
        if direction == "LONG":
            return (exit_price - entry_avg) * qty
        return (entry_avg - exit_price) * qty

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
        opposite: Direction = "SHORT" if direction == "LONG" else "LONG"
        key = (symbol, direction)
        pos = self.positions.get(key) or PositionState()
        self.positions[key] = pos
        opp_key = (symbol, opposite)
        opp_pos = self.positions.get(opp_key) or PositionState()
        self.positions[opp_key] = opp_pos

        self.fees += fee

        remaining_qty = qty
        closed_info = None

        # В one-way режиме биржа часто шлёт только side=1/3 (buy/sell) без 2/4.
        # Тогда вход противоположной стороны фактически сначала закрывает текущую позицию.
        if action == "OPEN" and opp_pos.qty > 0 and remaining_qty > 0:
            close_qty = min(remaining_qty, opp_pos.qty)
            fee_part = fee * (close_qty / qty) if qty > 0 else 0.0
            pnl = self._calc_close_pnl(opposite, opp_pos.avg_entry, price, close_qty) - fee_part
            self.realized_pnl += pnl

            opp_pos.qty -= close_qty
            remaining_qty -= close_qty

            if opp_pos.qty <= 1e-12:
                opp_pos.qty = 0.0
                entry_avg = opp_pos.avg_entry
                opp_pos.avg_entry = 0.0
                roi = None
                if leverage and leverage > 0 and entry_avg > 0:
                    margin = (close_qty * entry_avg) / leverage
                    roi = pnl / margin if margin > 0 else None
                closed_info = {
                    "symbol": symbol,
                    "direction": opposite,
                    "qty_closed": close_qty,
                    "entry_avg": entry_avg,
                    "exit_avg": price,
                    "realized_pnl": pnl,
                    "fees": fee_part,
                    "roi": roi,
                }

            if remaining_qty <= 1e-12:
                return closed_info

        if action == "OPEN":
            # средняя цена входа (weighted average)
            new_qty = pos.qty + remaining_qty
            if new_qty > 0:
                pos.avg_entry = (pos.avg_entry * pos.qty + price * remaining_qty) / new_qty if pos.qty > 0 else price
                pos.qty = new_qty
            return closed_info

        # CLOSE
        close_qty = min(qty, pos.qty)
        if close_qty <= 0:
            return None

        if direction == "LONG":
            pnl = self._calc_close_pnl("LONG", pos.avg_entry, price, close_qty)
        else:
            pnl = self._calc_close_pnl("SHORT", pos.avg_entry, price, close_qty)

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