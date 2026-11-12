"""DividendManager — handles corporate actions (dividends, bonus shares, suspensions)."""

from __future__ import annotations

import logging
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pandas as pd

from traderharness.core.portfolio import Portfolio
from traderharness.data.dividend_events import action_terms, validated_day_actions
from traderharness.paths import dataset_dir

logger = logging.getLogger(__name__)

DATASET_DIR = dataset_dir()
TWO_PLACES = Decimal("0.01")


class DividendManager:
    """Manages dividend/bonus/transfer actions during backtest."""

    def __init__(self, dataset_dir: Path | None = None) -> None:
        self._dir = dataset_dir or DATASET_DIR
        self._dividends: pd.DataFrame = pd.DataFrame()

    def load(self) -> None:
        path = self._dir / "dividends.parquet"
        if path.exists():
            self._dividends = pd.read_parquet(path)
            for column in ("ex_date", "ann_date", "record_date", "report_date", "implemented_available_at"):
                if column not in self._dividends:
                    continue
                try:
                    dates = pd.to_datetime(self._dividends[column], format="mixed", errors="raise")
                except (ValueError, TypeError) as error:
                    raise ValueError(f"分红数据 {column} 包含无效日期，需核验") from error
                if column == "ex_date":
                    self._dividends[column] = dates.dt.date
            logger.info("Dividends loaded: %d rows", len(self._dividends))
        else:
            logger.warning("dividends.parquet not found at %s", path)

    def process_day(self, current_date: date, portfolio: Portfolio) -> list[dict]:
        """Process corporate actions for current_date. Returns action log."""
        if self._dividends.empty:
            return []

        actions = []
        today_events = self._dividends[
            (self._dividends["ex_date"] == current_date) & self._dividends["stock_code"].isin(portfolio.positions)
        ]
        events = validated_day_actions(today_events)
        # Independent report-period actions on the same day all use the opening
        # holding, never shares credited by an earlier action in this loop.
        base = {code: (pos.quantity, pos.avg_cost * pos.quantity) for code, pos in portfolio.positions.items()}
        updates = {}

        for row in events:
            code = row["stock_code"]
            if code not in portfolio.positions:
                continue

            pos = portfolio.positions[code]
            original_qty, total_cost = base[code]
            bonus, transfer, cash_div, _ = action_terms(row)
            update = updates.setdefault(code, dict(quantity=original_qty, cash=Decimal(0), avg_cost=pos.avg_cost))

            action = {
                "stock_code": code,
                "type": "corporate_action",
                "date": str(current_date),
                "original_quantity": original_qty,
            }

            # Bonus shares + transfer shares (per 10 shares)
            share_ratio = (bonus + transfer) / 10.0
            if share_ratio > 0:
                new_shares = int(original_qty * (Decimal(str(bonus)) + Decimal(str(transfer))) / 10)
                update["quantity"] += new_shares
                # Adjust avg_cost to maintain total cost basis
                if update["quantity"] > 0:
                    update["avg_cost"] = (total_cost / update["quantity"]).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
                action["new_shares"] = new_shares
                action["share_ratio"] = share_ratio

            # Cash dividend (per 10 shares, pre-tax)
            if cash_div > 0:
                dividend_amount = (Decimal(str(cash_div)) * original_qty / 10).quantize(
                    TWO_PLACES, rounding=ROUND_HALF_UP
                )
                update["cash"] += dividend_amount
                action["cash_dividend"] = float(dividend_amount)

            desc_parts = []
            if bonus > 0:
                desc_parts.append(f"10送{bonus:.0f}")
            if transfer > 0:
                desc_parts.append(f"10转{transfer:.0f}")
            if cash_div > 0:
                desc_parts.append(f"10派{cash_div:.2f}元")
            action["description"] = "、".join(desc_parts)

            actions.append(action)

        # All event identities, terms and resulting amounts have now been
        # checked. A later invalid row cannot leave an earlier partial payment.
        for code, update in updates.items():
            pos = portfolio.positions[code]
            pos.quantity = update["quantity"]
            pos.avg_cost = update["avg_cost"]
            portfolio.cash += update["cash"]
        for action in actions:
            code = action["stock_code"]
            logger.info(
                "Corporate action: %s %s (qty %d→%d)",
                code,
                action["description"],
                action["original_quantity"],
                portfolio.positions[code].quantity,
            )

        return actions
