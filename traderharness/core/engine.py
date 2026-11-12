"""BacktestEngine — 回测启动时一次性加载全市场数据，回测过程中纯内存读取。

设计原则：
1. 初始化时全量加载（一次 I/O）
2. 回测过程中零 I/O — 所有数据从内存 dict 查询
3. TradingBus 只是 全局数据 + 日期隔离 的视图
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

import pandas as pd

from traderharness.core.calendar import TradingCalendar
from traderharness.core.events import EventBus
from traderharness.core.market_profile import AShareProfile, MarketProfile, historical_stamp_tax_rate
from traderharness.core.portfolio import Portfolio, PortfolioView
from traderharness.data.dividend_manager import DividendManager
from traderharness.data.news_data_manager import NewsDataManager

logger = logging.getLogger(__name__)

TWO_PLACES = Decimal("0.01")


class DataProvider(Protocol):
    """Data backend protocol."""

    async def get_daily_bars(self, stock_code: str, start: date, end: date) -> pd.DataFrame: ...
    async def get_stock_list(self) -> list[dict]: ...


@dataclass
class EngineConfig:
    initial_cash: Decimal = Decimal("1000000")
    profile: MarketProfile | None = None
    calendar: TradingCalendar | None = None
    dataset_dir: str | None = None
    mask_entities: bool = False
    entity_mask_seed: int | str = 0
    entity_mask_style: str = "permutation"
    cancel_check: Callable[[], bool] | None = None
    resume_state: dict[str, Any] | None = None
    checkpoint_callback: Callable[[dict[str, Any]], None] | None = None
    checkpoint_context: dict[str, Any] = field(default_factory=dict)
    phase_schedule: bool = False
    paper_account: Any = None


@dataclass
class EngineResult:
    trading_days: int = 0
    start_date: date | None = None
    end_date: date | None = None
    agent_data: dict[str, dict[str, Any]] = field(default_factory=dict)
    failed_agents: dict[str, str] = field(default_factory=dict)
    data_visibility: dict[str, Any] = field(default_factory=dict)


class AgentExecutionError(RuntimeError):
    """Raised when one or more agents raise during ``BacktestEngine.run``.

    The environment must fail closed instead of silently logging and
    continuing as if the run had succeeded. The partial ``EngineResult``
    (with per-agent failure reasons in ``result.failed_agents`` and
    ``result.agent_data[agent_id]["error"]``) is attached so callers that
    want to inspect or persist a failed run can still do so.
    """

    def __init__(self, message: str, result: EngineResult) -> None:
        super().__init__(message)
        self.result = result


class MarketData:
    """全市场数据容器 — 回测启动时一次性加载，回测过程中只读。"""

    def __init__(self) -> None:
        self._data: dict[str, pd.DataFrame] = {}
        self._5min_data: dict[str, pd.DataFrame] = {}

    async def load_all(self, provider: DataProvider, start: date, end: date) -> None:
        """一次性加载全市场数据到内存。

        数据源优先级：
        1. ParquetProvider（测试用，从指定目录读多个文件）
        2. Simple providers (test/custom) — use get_daily_bars interface
        3. MarketDataManager（生产用，单文件 daily.parquet / 5min.parquet）
        """
        from pathlib import Path

        # Paper trading supplies a point-in-time snapshot directly so it can
        # preload daily history without reading a completed intraday session.
        # Live minute bars are appended only at explicit phase barriers.
        if hasattr(provider, "load_market_snapshot"):
            daily, minute = await provider.load_market_snapshot(start, end)
            self._ingest_combined_df(daily, is_5min=False)
            self._ingest_combined_df(minute, is_5min=True)
            return

        # 路径1：测试/自定义目录（多文件模式）
        if hasattr(provider, "_data_dir"):
            data_dir = Path(provider._data_dir)
            if data_dir.exists() and len(list(data_dir.glob("*.parquet"))) > 0:
                self._load_multi_file_dir(data_dir)
                dir_5min = data_dir.parent / "market_data_5min"
                if dir_5min.exists():
                    self._load_multi_file_dir(dir_5min, is_5min=True)
                return

        # 路径2：Simple test providers without _data_dir and without _use_manager flag
        if not getattr(provider, "_use_manager", False):
            stocks = await provider.get_stock_list()
            has_5min_hook = hasattr(provider, "get_5min_bars")
            for stock_info in stocks:
                code = stock_info if isinstance(stock_info, str) else stock_info.get("code", "")
                if not code:
                    continue
                df = await provider.get_daily_bars(code, start, end)
                if df is not None and not df.empty:
                    if "date" in df.columns:
                        if pd.api.types.is_datetime64_any_dtype(df["date"]):
                            df["date"] = df["date"].dt.date
                        elif not all(isinstance(d, date) for d in df["date"].head(1)):
                            df["date"] = pd.to_datetime(df["date"]).dt.date
                    self._data[code] = df
                # Optional: providers may also expose 5-minute bars (test/custom
                # fixtures). Production loading always goes through path 3 below.
                if has_5min_hook:
                    min5_df = await provider.get_5min_bars(code, start, end)
                    if min5_df is not None and not min5_df.empty:
                        if "date" in min5_df.columns and not all(isinstance(d, date) for d in min5_df["date"].head(1)):
                            min5_df["date"] = pd.to_datetime(min5_df["date"]).dt.date
                        self._5min_data[code] = min5_df
            if self._data:
                logger.info("Loaded %d stocks via provider interface", len(self._data))
                return

        # 路径3：单文件缓存（生产用）
        from traderharness.data.market_data_manager import MarketDataManager

        manager = MarketDataManager()

        daily_df = manager.load_daily()
        self._ingest_combined_df(daily_df, is_5min=False)

        min5_df = manager.load_5min()
        self._ingest_combined_df(min5_df, is_5min=True)

    def _ingest_combined_df(self, df: pd.DataFrame, is_5min: bool = False) -> None:
        """将合并的 DataFrame（含 stock_code 列）拆分为 per-stock dict。"""
        if df.empty or "stock_code" not in df.columns:
            return
        store = self._5min_data if is_5min else self._data
        for code, group in df.groupby("stock_code"):
            store[code] = group.drop(columns=["stock_code"]).reset_index(drop=True)
        label = "5min" if is_5min else "daily"
        logger.info("%s data ingested: %d stocks", label, len(store))

    def _load_multi_file_dir(self, directory: Path, is_5min: bool = False) -> None:
        """从多文件目录读取（兼容测试 fixtures）。"""
        files = list(Path(directory).glob("*.parquet"))
        if not files:
            return
        store = self._5min_data if is_5min else self._data
        for f in files:
            try:
                df = pd.read_parquet(f)
                if "date" in df.columns:
                    if pd.api.types.is_datetime64_any_dtype(df["date"]):
                        df["date"] = df["date"].dt.date
                    else:
                        df["date"] = pd.to_datetime(df["date"]).dt.date
                if not df.empty:
                    store[f.stem] = df
            except Exception:
                pass
        label = "5min" if is_5min else "daily"
        logger.info("%s data loaded: %d stocks from %s", label, len(store), directory)

    def get(self, stock_code: str) -> pd.DataFrame:
        return self._data.get(stock_code, pd.DataFrame())

    def all_codes(self) -> list[str]:
        return list(self._data.keys())

    def get_5min(self, stock_code: str) -> pd.DataFrame:
        """获取5分钟线数据（如果已加载）。"""
        return self._5min_data.get(stock_code, pd.DataFrame())

    def load_5min(self, stock_code: str, df: pd.DataFrame) -> None:
        """手动加载5分钟线数据。"""
        self._5min_data[stock_code] = df

    def __len__(self) -> int:
        return len(self._data)

    def __contains__(self, code: str) -> bool:
        return code in self._data


class TradingBus:
    """交易总线 — 对全局 MarketData 做日期隔离视图 + 交易执行。

    不做任何 I/O，所有数据从内存中的 MarketData 读取。
    """

    def __init__(
        self,
        market_data: MarketData,
        profile: MarketProfile,
        portfolio: Portfolio,
        event_bus: EventBus,
    ) -> None:
        self._market = market_data
        self._profile = profile
        self._portfolio = portfolio
        self._event_bus = event_bus
        self._current_date: date | None = None
        self._traded_today: set[str] = set()
        self.trade_history: list[dict] = []
        self._day_index: int = 0
        self._total_days: int = 0
        self._news_manager: NewsDataManager | None = None
        self._corporate_actions_today: list[dict] = []
        self._conditional_orders: dict[str, dict[str, Any]] = {}
        self._conditional_order_events: list[dict[str, Any]] = []
        self._next_conditional_order_id = 1
        self._paper_execution = None
        self._preserve_legacy_bar_order = False
        self._preserve_legacy_fees = False

    @property
    def current_date(self) -> date | None:
        return self._current_date

    @property
    def portfolio(self) -> PortfolioView:
        return PortfolioView(self._portfolio)

    @property
    def market(self) -> MarketData:
        return self._market

    def _set_date(self, d: date) -> None:
        self._current_date = d
        self._traded_today = set()
        self._corporate_actions_today = []

    def export_state(self) -> dict[str, Any]:
        return deepcopy(
            {
                "portfolio": self._portfolio.export_state(),
                "current_date": self._current_date,
                "traded_today": self._traded_today,
                "trade_history": self.trade_history,
                "day_index": self._day_index,
                "total_days": self._total_days,
                "corporate_actions_today": self._corporate_actions_today,
                "conditional_orders": self._conditional_orders,
                "conditional_order_events": self._conditional_order_events,
                "next_conditional_order_id": self._next_conditional_order_id,
            }
        )

    def restore_state(self, state: dict[str, Any]) -> None:
        state = deepcopy(state)
        self._portfolio.restore_state(state.pop("portfolio"))
        for key, value in state.items():
            attribute = key if key == "trade_history" else f"_{key}"
            if key not in {
                "current_date",
                "traded_today",
                "trade_history",
                "day_index",
                "total_days",
                "corporate_actions_today",
                "conditional_orders",
                "conditional_order_events",
                "next_conditional_order_id",
            }:
                raise ValueError(f"unknown bus checkpoint field: {key}")
            setattr(self, attribute, value)

    def get_daily_bars(self, stock_code: str, days: int = 20) -> pd.DataFrame:
        """获取日K线（严格日期隔离：不含当天）。纯内存读取。"""
        df = self._market.get(stock_code)
        if df.empty:
            return df
        filtered = df[df["date"] < self._current_date]
        return filtered.tail(days)

    def get_5min_bars(self, stock_code: str, target_date: date | None = None) -> pd.DataFrame:
        """获取5分钟K线。如果 MarketData 中有5分钟数据则返回，否则返回空。"""
        target = target_date or self._current_date
        df = self._market.get_5min(stock_code)
        if df.empty:
            return df
        if "date" in df.columns:
            df = df[df["date"] == target]
        if not self._preserve_legacy_bar_order and "datetime" in df.columns:
            # Parquet row order is not a market clock. Return an ordered view;
            # never mutate the shared preload or let later rows pick stale fills.
            df = df.sort_values("datetime", kind="stable")
        return df

    def get_stock_price(self, stock_code: str) -> dict | None:
        """获取最新价格（前一个交易日的收盘价）。"""
        df = self._market.get(stock_code)
        if df.empty:
            return None
        filtered = df[df["date"] < self._current_date]
        if filtered.empty:
            return None
        last = filtered.iloc[-1]
        prev = filtered.iloc[-2] if len(filtered) >= 2 else last
        prev_close = float(prev["close"])
        change_pct = ((float(last["close"]) - prev_close) / prev_close * 100) if prev_close != 0 else 0.0
        return {
            "stock_code": stock_code,
            "date": str(last["date"]),
            "close": round(float(last["close"]), 2),
            "change_pct": round(change_pct, 2),
        }

    def get_execution_price(self, stock_code: str, window: str = "open") -> Decimal | None:
        """获取当天成交价 — 用子窗口最后一根5分钟bar的收盘价撮合。

        window 值:
          "open_1": 9:35~9:50 最后bar close
          "open_2": 9:55~10:00 最后bar close (or "open" legacy)
          "close_1": 14:35~14:50 最后bar close
          "close_2": 14:55~15:00 最后bar close (or "close" legacy)

        撮合公平：只允许用当前子窗口内已经"发生过"的5分钟bar成交。
        如果5分钟数据不可用，返回 None —— 绝不回退到日线 open/close，
        否则等价于让 Agent 看完整交易日再挑一个更优价格成交，破坏撮合公平性。
        """
        bars_5m = self.get_5min_bars(stock_code)
        if bars_5m.empty or "datetime" not in bars_5m.columns:
            return None

        minutes = bars_5m["datetime"].dt.hour * 60 + bars_5m["datetime"].dt.minute

        time_ranges = {
            "open_1": (9 * 60 + 35, 9 * 60 + 50),
            "open_2": (9 * 60 + 55, 10 * 60),
            "open": (9 * 60 + 35, 10 * 60),
            "close_1": (14 * 60 + 35, 14 * 60 + 50),
            "close_2": (14 * 60 + 55, 15 * 60),
            "close": (14 * 60 + 35, 15 * 60),
        }

        t_range = time_ranges.get(window, time_ranges["open"])
        window_bars = bars_5m[(minutes >= t_range[0]) & (minutes <= t_range[1])]

        if window_bars.empty:
            return None
        return Decimal(str(window_bars.iloc[-1]["close"])).quantize(TWO_PLACES)

    @staticmethod
    def _phase_cutoff_minute(phase: str) -> int:
        return {
            "pre_market": -1,
            "open_1": 9 * 60 + 50,
            "open_2": 10 * 60,
            "close_1": 14 * 60 + 50,
            "close_2": 15 * 60,
        }.get(phase, -1)

    @staticmethod
    def _conditional_window_range(window: str) -> tuple[int, int]:
        ranges = {
            "open_1": (9 * 60 + 35, 9 * 60 + 50),
            "open_2": (9 * 60 + 55, 10 * 60),
            # No model decision occurs at midday, but environment-owned
            # conditions must continue observing the chronological bar stream.
            "midday_close_1": (10 * 60 + 5, 14 * 60 + 50),
            "close_1": (14 * 60 + 35, 14 * 60 + 50),
            "close_2": (14 * 60 + 55, 15 * 60),
            "paper": (9 * 60 + 35, 15 * 60),
        }
        if window not in ranges:
            raise ValueError(f"无效条件单扫描窗口: {window}")
        return ranges[window]

    def _condition_activation_minute(self, phase: str) -> int:
        if self._paper_execution is not None:
            from traderharness.core.paper_execution import MARKET_TIMEZONE

            now = self._paper_execution.now().astimezone(MARKET_TIMEZONE)
            return now.hour * 60 + now.minute
        return self._phase_cutoff_minute(phase)

    def create_conditional_order(
        self,
        *,
        agent_id: str,
        stock_code: str,
        side: str,
        quantity: int,
        comparator: str,
        trigger_price: Decimal,
        reasoning: str,
        created_phase: str = "pre_market",
        protective: bool = False,
        expires_day_index: int | None = None,
        not_before_day_index: int | None = None,
        max_positions: int | None = None,
        max_position_pct: float | None = None,
    ) -> dict:
        """Create an environment-owned condition without executing it.

        Trigger evaluation is based on successive 5-minute *close* prices. A
        condition created after a sub-window is never evaluated against bars
        that were already visible when it was created.
        """
        if self._current_date is None:
            raise ValueError("交易日未设置")
        if side not in {"buy", "sell"}:
            raise ValueError("条件单 action 必须是 buy 或 sell")
        if comparator not in {"price_lte", "price_gte", "price_lt", "price_gt"}:
            raise ValueError("条件单 comparator 必须是 price_lte、price_gte、price_lt 或 price_gt")
        trigger = Decimal(str(trigger_price)).quantize(TWO_PLACES)
        if trigger <= 0:
            raise ValueError("条件单触发价必须大于0")
        quantity = int(quantity)
        if side == "buy" and quantity <= 0:
            raise ValueError("买入条件单数量必须大于0")
        if protective and (side != "sell" or quantity != 0):
            raise ValueError("保护条件单必须卖出全部可卖数量(quantity=0)")
        if side == "sell" and stock_code not in self._portfolio.positions:
            raise ValueError(f"未持有 {stock_code}，不能创建卖出条件单")
        active_count = sum(order["status"] == "active" for order in self._conditional_orders.values())
        if active_count >= 64:
            raise ValueError("活动条件单数量已达上限(64)")

        # Avoid bare six-digit substrings: entity masking treats those as
        # A-share codes and must never rewrite an execution-state identifier.
        order_id = f"cond-{self._next_conditional_order_id:04d}"
        self._next_conditional_order_id += 1
        order = {
            "order_id": order_id,
            "agent_id": str(agent_id),
            "stock_code": str(stock_code),
            "side": side,
            "quantity": quantity,
            "comparator": comparator,
            "trigger_price": float(trigger),
            "reasoning": str(reasoning),
            "protective": bool(protective),
            "status": "active",
            "created_day_index": self._day_index,
            "created_phase": created_phase,
            "active_after_minute": self._condition_activation_minute(created_phase),
            "not_before_day_index": (
                int(not_before_day_index) if not_before_day_index is not None else self._day_index
            ),
            "expires_day_index": (int(expires_day_index) if expires_day_index is not None else None),
            "max_positions": int(max_positions) if max_positions is not None else None,
            "max_position_pct": (float(max_position_pct) if max_position_pct is not None else None),
            "revisions": [],
            "attempts": [],
        }
        self._conditional_orders[order_id] = order
        self._record_conditional_event("created", order)
        return dict(order)

    def update_conditional_order(
        self,
        order_id: str,
        *,
        trigger_price: Decimal | None = None,
        quantity: int | None = None,
        reasoning: str = "",
        created_phase: str | None = None,
        not_before_day_index: int | None = None,
    ) -> dict:
        order = self._conditional_orders.get(str(order_id))
        if order is None:
            return {"success": False, "error": f"未知条件单: {order_id}"}
        if order["status"] != "active":
            return {"success": False, "error": f"条件单不是活动状态: {order_id}"}
        changes: dict[str, Any] = {}
        if trigger_price is not None:
            trigger = Decimal(str(trigger_price)).quantize(TWO_PLACES)
            if trigger <= 0:
                return {"success": False, "error": "条件单触发价必须大于0"}
            old_trigger = Decimal(str(order["trigger_price"]))
            if order.get("protective") and order["side"] == "sell" and trigger < old_trigger:
                return {"success": False, "error": "多头保护止损只能上移，不能下调放宽风险"}
            if trigger != old_trigger:
                changes["trigger_price"] = {"from": float(old_trigger), "to": float(trigger)}
                order["trigger_price"] = float(trigger)
        if quantity is not None:
            new_quantity = int(quantity)
            if order["side"] == "buy" and new_quantity <= 0:
                return {"success": False, "error": "买入条件单数量必须大于0"}
            if order.get("protective") and new_quantity != 0:
                return {"success": False, "error": "保护条件单必须保持全部卖出(quantity=0)"}
            if new_quantity != order["quantity"]:
                changes["quantity"] = {"from": order["quantity"], "to": new_quantity}
                order["quantity"] = new_quantity
        if not changes:
            return {"success": False, "error": "条件单没有发生变化"}
        revision = {
            "day_index": self._day_index,
            "reasoning": str(reasoning),
            "changes": changes,
        }
        order["revisions"].append(revision)
        if created_phase:
            order["created_day_index"] = self._day_index
            order["active_after_minute"] = self._condition_activation_minute(created_phase)
        if not_before_day_index is not None:
            order["not_before_day_index"] = int(not_before_day_index)
        self._record_conditional_event("updated", order, revision=revision)
        return {"success": True, "order": dict(order)}

    def cancel_conditional_order(self, order_id: str, *, reasoning: str = "") -> dict:
        order = self._conditional_orders.get(str(order_id))
        if order is None:
            return {"success": False, "error": f"未知条件单: {order_id}"}
        if order["status"] != "active":
            return {"success": False, "error": f"条件单不是活动状态: {order_id}"}
        order["status"] = "cancelled"
        order["cancelled_day_index"] = self._day_index
        order["cancel_reasoning"] = str(reasoning)
        self._record_conditional_event("cancelled", order)
        return {"success": True, "order": dict(order)}

    def list_conditional_orders(self, *, status: str | None = "active") -> list[dict]:
        orders = self._conditional_orders.values()
        if status not in (None, "all"):
            orders = [order for order in orders if order["status"] == status]
        return [dict(order) for order in sorted(orders, key=lambda item: item["order_id"])]

    @property
    def conditional_order_events(self) -> list[dict]:
        return [dict(event) for event in self._conditional_order_events]

    def _record_conditional_event(self, event: str, order: dict, **extra: Any) -> None:
        payload = {
            "event_type": event,
            "order_id": order["order_id"],
            "stock_code": order["stock_code"],
            "date": str(self._current_date),
            "day_index": self._day_index,
            **extra,
        }
        self._conditional_order_events.append(payload)
        self._event_bus.emit("conditional_order", **payload)

    @staticmethod
    def _condition_matches(order: dict, price: Decimal) -> bool:
        trigger = Decimal(str(order["trigger_price"]))
        if order["comparator"] == "price_lte":
            return price <= trigger
        if order["comparator"] == "price_lt":
            return price < trigger
        if order["comparator"] == "price_gt":
            return price > trigger
        return price >= trigger

    def _conditional_buy_risk_error(self, order: dict, price: Decimal, timestamp: Any) -> str | None:
        if order["side"] != "buy":
            return None
        code = order["stock_code"]
        max_positions = order.get("max_positions")
        if (
            max_positions is not None
            and code not in self._portfolio.positions
            and len(self._portfolio.positions) >= int(max_positions)
        ):
            return f"持仓只数已达条件单上限({max_positions}只)"
        max_pct = order.get("max_position_pct")
        if max_pct is None:
            return None
        prices: dict[str, Decimal] = {}
        for held_code, position in self._portfolio.positions.items():
            if held_code == code:
                prices[held_code] = price
                continue
            bars = self.get_5min_bars(held_code)
            visible = bars[bars["datetime"] <= timestamp] if not bars.empty else bars
            if not visible.empty:
                prices[held_code] = Decimal(str(visible.iloc[-1]["close"])).quantize(TWO_PLACES)
                continue
            daily = self._market.get(held_code)
            prior = daily[daily["date"] < self._current_date] if not daily.empty else daily
            if not prior.empty:
                prices[held_code] = Decimal(str(prior.iloc[-1]["close"])).quantize(TWO_PLACES)
            else:
                prices[held_code] = position.avg_cost
        total_assets = self._portfolio.total_value(prices)
        quantity = self._profile.round_lot(int(order["quantity"]))
        existing = self._portfolio.positions.get(code)
        position_after = price * (quantity + (existing.quantity if existing else 0))
        if total_assets > 0 and float(position_after / total_assets * 100) > float(max_pct):
            return f"触发后{code}仓位超过上限{float(max_pct):.0f}%"
        return None

    def process_conditional_orders(self, agent_id: str, window: str) -> list[dict]:
        """Evaluate active conditions chronologically against newly revealed bars."""
        if self._current_date is None:
            return []
        start_minute, end_minute = self._conditional_window_range(window)
        candidates: list[tuple[Any, str, Decimal]] = []
        for order in self._conditional_orders.values():
            if order["status"] != "active" or order["agent_id"] != agent_id:
                continue
            if self._day_index < int(order.get("not_before_day_index", 0)):
                continue
            expiry = order.get("expires_day_index")
            if expiry is not None and self._day_index > int(expiry):
                order["status"] = "expired"
                self._record_conditional_event("expired", order)
                continue
            if order["side"] == "sell" and order["stock_code"] not in self._portfolio.positions:
                order["status"] = "cancelled"
                order["cancel_reasoning"] = "position no longer held"
                self._record_conditional_event("cancelled", order)
                continue
            bars = self.get_5min_bars(order["stock_code"])
            if bars.empty or "datetime" not in bars.columns:
                continue
            minutes = bars["datetime"].dt.hour * 60 + bars["datetime"].dt.minute
            visible = bars[(minutes >= start_minute) & (minutes <= end_minute)].sort_values("datetime", kind="stable")
            if order["created_day_index"] == self._day_index:
                visible = visible[
                    (visible["datetime"].dt.hour * 60 + visible["datetime"].dt.minute)
                    > int(order["active_after_minute"])
                ]
            for _, bar in visible.iterrows():
                if self._paper_execution is not None:
                    timestamp = pd.Timestamp(bar["datetime"])
                    if timestamp > pd.Timestamp(self._paper_execution.now()).tz_localize(None):
                        continue
                    last_checked = order.get("last_evaluated_at")
                    if last_checked is not None and timestamp <= pd.Timestamp(last_checked):
                        continue
                    order["last_evaluated_at"] = timestamp.isoformat()
                price = Decimal(str(bar["close"])).quantize(TWO_PLACES)
                if self._condition_matches(order, price):
                    candidates.append((bar["datetime"], order["order_id"], price))
                    if self._paper_execution is None:
                        break

        outcomes: list[dict] = []
        for timestamp, order_id, price in sorted(candidates, key=lambda item: (item[0], item[1])):
            order = self._conditional_orders[order_id]
            if order["status"] != "active":
                continue
            risk_error = self._conditional_buy_risk_error(order, price, timestamp)
            if risk_error:
                result = {"success": False, "error": risk_error}
            else:
                result = self.place_order(
                    agent_id=agent_id,
                    stock_code=order["stock_code"],
                    side=order["side"],
                    quantity=order["quantity"],
                    reasoning=order["reasoning"],
                    window=window,
                    _execution_price=price,
                    _execution_time=timestamp,
                    _conditional_order_id=order_id,
                )
            attempt = {
                "date": str(self._current_date),
                "day_index": self._day_index,
                "time": timestamp.strftime("%H:%M:%S"),
                "price": float(price),
                "success": bool(result.get("success")),
                "error": result.get("error"),
            }
            order["attempts"].append(attempt)
            if result.get("success"):
                order["status"] = "triggered"
                order["triggered_day_index"] = self._day_index
                order["triggered_time"] = timestamp.strftime("%H:%M:%S")
                self._record_conditional_event("triggered", order, trade=result["trade"])
            else:
                self._record_conditional_event("trigger_failed", order, attempt=attempt)
            outcomes.append({"order_id": order_id, **result})
        return outcomes

    def place_order(
        self,
        agent_id: str,
        stock_code: str,
        side: str,
        quantity: int,
        stock_name: str = "",
        reasoning: str = "",
        window: str = "open",
        *,
        _execution_price: Decimal | None = None,
        _execution_time: Any = None,
        _conditional_order_id: str | None = None,
    ) -> dict:
        """执行交易订单。唯一的下单入口 — tool handler 和 simple agent 都调用此方法。"""
        if self._current_date is None:
            return {"success": False, "error": "交易日未设置"}
        if stock_code in self._traded_today:
            return {"success": False, "error": f"{stock_code} 今天已交易过"}

        paper_quote = None
        if self._paper_execution is not None:
            paper_quote = self._paper_execution.validate(self, stock_code, window, _execution_time)
            if not paper_quote["success"]:
                return paper_quote

        if _execution_price is not None:
            condition = self._conditional_orders.get(str(_conditional_order_id))
            if condition is None or condition.get("status") != "active":
                return {"success": False, "error": "无效的内部条件单成交上下文"}
            price = Decimal(str(_execution_price)).quantize(TWO_PLACES)
        elif paper_quote is not None:
            price = paper_quote["price"]
        else:
            price = self.get_execution_price(stock_code, window)
        if price is None:
            return {
                "success": False,
                "error": (
                    f"{stock_code} 当前子窗口({window})无5分钟K线数据，无法确定成交价。"
                    "请等待下一交易窗口再下单，或确认该股票当天是否停牌/无行情。"
                ),
            }

        # 涨跌停检查
        df = self._market.get(stock_code)
        if not df.empty:
            prev_data = df[df["date"] < self._current_date]
            if not prev_data.empty:
                prev_close = Decimal(str(prev_data.iloc[-1]["close"])).quantize(TWO_PLACES)
                limit_up, limit_down = self._profile.price_limits(stock_code, prev_close)
                if price >= limit_up and side == "buy":
                    return {
                        "success": False,
                        "error": f"{stock_code} 涨停封板，无法买入 (涨停价 {limit_up})",
                    }
                if price <= limit_down and side == "sell":
                    return {
                        "success": False,
                        "error": f"{stock_code} 跌停封板，无法卖出 (跌停价 {limit_down})",
                    }

        try:
            if side == "buy":
                qty = self._profile.round_lot(quantity)
                if qty <= 0:
                    return {"success": False, "error": f"买入数量 {quantity} 不足1手（100股）"}
                trade = self._portfolio.buy(stock_code, stock_name or stock_code, price, qty, self._current_date)
            elif side == "sell":
                pos = self._portfolio.positions.get(stock_code)
                if pos is None:
                    return {"success": False, "error": f"未持有 {stock_code}"}
                sellable = pos.sellable_quantity(self._current_date)
                qty = min(quantity, sellable) if quantity > 0 else sellable
                if qty <= 0:
                    return {"success": False, "error": f"{stock_code} T+1限制，今日无可卖数量"}
                avg_cost = pos.avg_cost
                tax_rate = (
                    Decimal("0.001") if self._preserve_legacy_fees else historical_stamp_tax_rate(self._current_date)
                )
                trade = self._portfolio.sell(stock_code, price, qty, self._current_date, stamp_tax_rate=tax_rate)
                trade["pnl"] = float(trade["net_income"]) - float(avg_cost * qty)
            else:
                return {"success": False, "error": f"无效操作: {side}"}
        except ValueError as e:
            return {"success": False, "error": str(e)}

        if paper_quote is not None:
            _execution_time = paper_quote["submitted_at"]
            trade["quote_as_of"] = paper_quote["quote_as_of"]
            trade["submitted_at"] = paper_quote["submitted_at"].isoformat()
            trade["execution_mode"] = "paper_live"
        trade["signal_reasoning"] = reasoning
        trade["window"] = window
        trade["date"] = str(self._current_date)
        if _execution_time is not None:
            trade["execution_time"] = (
                _execution_time.strftime("%H:%M:%S") if hasattr(_execution_time, "strftime") else str(_execution_time)
            )
            trade["execution_day_index"] = self._day_index
        if _conditional_order_id is not None:
            trade["conditional_order_id"] = str(_conditional_order_id)
        self._traded_today.add(stock_code)
        self.trade_history.append(trade)
        self._event_bus.emit("order_placed", trade=trade, agent_id=agent_id)
        if side == "sell" and stock_code not in self._portfolio.positions:
            for order in self._conditional_orders.values():
                if (
                    order["stock_code"] == stock_code
                    and order["side"] == "sell"
                    and order["status"] == "active"
                    and order["order_id"] != _conditional_order_id
                ):
                    order["status"] = "cancelled"
                    order["cancel_reasoning"] = "position fully exited"
                    self._record_conditional_event("cancelled", order)
        return {"success": True, "trade": trade}


class BacktestEngine:
    """回测引擎：启动时全量加载数据，逐日驱动 Agent。"""

    def __init__(
        self,
        config: EngineConfig,
        data_provider: DataProvider | None = None,
        event_bus: EventBus | None = None,
    ) -> None:
        self._config = config
        self._data_provider = data_provider
        self._event_bus = event_bus or EventBus()
        self._profile = config.profile or AShareProfile()
        self._calendar = config.calendar or TradingCalendar()
        self._entity_masker = None

        dataset_dir = Path(config.dataset_dir) if config.dataset_dir else None
        self._dividend_manager = DividendManager(dataset_dir=dataset_dir)
        self._news_manager = NewsDataManager(
            dataset_dir=dataset_dir,
            templated=config.mask_entities,
        )

    async def run(
        self,
        agents: list[Any],
        start_date: date,
        end_date: date,
        breakpoints: list[date] | None = None,
        warmup_days: int = 0,
    ) -> EngineResult:
        breakpoints_set = set(breakpoints) if breakpoints else set()
        from traderharness.data.news_load_policy import (
            CURRENT_NEWS_LOAD_POLICY,
            LEGACY_NEWS_LOAD_POLICY,
            validate_news_load_policy,
        )

        players = [getattr(getattr(agent, "llm_client", None), "_player", None) for agent in agents]
        is_recorded_replay = bool(players) and all(player is not None for player in players)
        news_load_policy = CURRENT_NEWS_LOAD_POLICY
        if is_recorded_replay:
            policies = {validate_news_load_policy(getattr(player, "news_load_policy", LEGACY_NEWS_LOAD_POLICY))
                        for player in players}
            if len(policies) != 1:
                raise ValueError("Conflicting news load policy declarations between replay agents")
            news_load_policy = policies.pop()

        # Local production runs fail closed before loading hundreds of
        # millions of rows. Test/replay providers remain injectable and are
        # responsible for their own bounded fixtures.
        if self._data_provider is None:
            from traderharness.data.coverage import DatasetCoverage
            from traderharness.paths import dataset_dir as default_dataset_dir

            coverage_root = Path(self._config.dataset_dir) if self._config.dataset_dir else default_dataset_dir()
            # Old recordings/checkpoints retain their original contract. New
            # production runs must validate all enabled sources before any turn.
            if not is_recorded_replay and not self._config.resume_state and not self._config.paper_account:
                from traderharness.data.preflight import require_backtest_data

                require_backtest_data(coverage_root, start_date, end_date,
                                      [{'allowed_tools': getattr(agent, 'allowed_tools', [])} for agent in agents])
            require_minute = (coverage_root / "5min_clean").is_dir()
            DatasetCoverage(coverage_root).assert_backtest_ready(
                start_date,
                end_date,
                require_minute=require_minute,
                validate_minute_integrity=not is_recorded_replay,
            )

        if warmup_days > 0:
            warmup_start = start_date - timedelta(days=int(warmup_days * 1.5))
            all_days = self._calendar.get_trading_days(warmup_start, end_date)
            trading_days = [d for d in all_days if d >= start_date]
        else:
            trading_days = self._calendar.get_trading_days(start_date, end_date)

        # ===== 一次性加载市场数据（按回测时间段过滤，大幅减少内存和启动时间）=====
        # warmup: 加载回测开始前 120 个交易日的数据（Agent 需要看历史 K 线）
        warmup_calendar_days = 180  # ~120 trading days
        data_start = start_date - timedelta(days=warmup_calendar_days)

        market_data = MarketData()
        if self._data_provider:
            await market_data.load_all(self._data_provider, data_start, end_date)
        else:
            from traderharness.data.market_data_manager import MarketDataManager

            manager = MarketDataManager()
            daily_df = manager.load_daily(start_date=data_start, end_date=end_date)
            market_data._ingest_combined_df(daily_df, is_5min=False)
            if manager.has_5min_cache():
                min5_df = manager.load_5min(start_date=start_date, end_date=end_date)
                market_data._ingest_combined_df(min5_df, is_5min=True)

        # Load news, dividend, and fundamentals data.
        # Skip when a test provider has no dataset directory.
        if self._config.dataset_dir or not self._data_provider:
            self._news_manager.load(start_date=start_date, end_date=end_date, news_load_policy=news_load_policy)
            self._dividend_manager.load()
        else:
            # Test mode with simple provider — don't load heavy auxiliary data
            pass

        self._business_segments_v13_df = None
        # Load fundamentals, business segments, valuation
        from traderharness.paths import dataset_dir as default_dataset_dir

        if self._config.dataset_dir:
            dataset_dir = Path(self._config.dataset_dir)
        elif not self._data_provider:
            dataset_dir = default_dataset_dir()
        else:
            # Test mode with simple provider — skip heavy data loading
            dataset_dir = None
        if dataset_dir is None:
            self._fundamentals_df = pd.DataFrame()
            self._business_segments_df = pd.DataFrame()
            self._valuation_df = pd.DataFrame()
        else:
            fundamentals_path = dataset_dir / "fundamentals.parquet"
            self._fundamentals_df = pd.DataFrame()
            if fundamentals_path.exists():
                self._fundamentals_df = pd.read_parquet(fundamentals_path)
                logger.info(
                    "Fundamentals loaded: %d rows, %d stocks",
                    len(self._fundamentals_df),
                    self._fundamentals_df["stock_code"].nunique()
                    if "stock_code" in self._fundamentals_df.columns
                    else 0,
                )

            segments_path = dataset_dir / "business_segments.parquet"
            self._business_segments_df = pd.DataFrame()
            if segments_path.exists():
                self._business_segments_df = pd.read_parquet(segments_path)
                logger.info(
                    "Business segments loaded: %d rows, %d stocks",
                    len(self._business_segments_df),
                    self._business_segments_df["stock_code"].nunique()
                    if "stock_code" in self._business_segments_df.columns
                    else 0,
                )

            if any(getattr(agent, 'prompt_contract_version', None) == 'v13' for agent in agents):
                from traderharness.data.business_segments import load_segments

                self._business_segments_v13_df = load_segments(dataset_dir, include_snapshots=True)

            valuation_path = dataset_dir / "valuation.parquet"
            self._valuation_df = pd.DataFrame()
            if valuation_path.exists():
                self._valuation_df = pd.read_parquet(valuation_path)
                if "date" in self._valuation_df.columns:
                    if pd.api.types.is_datetime64_any_dtype(self._valuation_df["date"]):
                        self._valuation_df["date"] = self._valuation_df["date"].dt.date
                    else:
                        self._valuation_df["date"] = pd.to_datetime(self._valuation_df["date"]).dt.date
                logger.info(
                    "Valuation loaded: %d rows, %d stocks",
                    len(self._valuation_df),
                    self._valuation_df["stock_code"].nunique() if "stock_code" in self._valuation_df.columns else 0,
                )

        # 为每个 agent 创建独立 portfolio + bus（共享同一份 market_data）
        buses: dict[str, TradingBus] = {}
        portfolios: dict[str, Portfolio] = {}
        entity_masker = None
        if self._config.mask_entities:
            from traderharness.core.entity_masking import EntityMasker
            from traderharness.data.entity_templates import build_alias_map
            from traderharness.data.stock_registry_loader import get_stock_registry
            from traderharness.paths import dataset_dir

            registry = get_stock_registry()
            codes = market_data.all_codes()
            names = {code: registry.get(code, {}).get("name", code) for code in codes}
            # Egress masking keeps using the loaded (possibly templated/windowed)
            # announcement frame so agent-visible prompts stay stable for replay.
            aliases: dict[str, set[str]] = {}
            announcements = self._news_manager.announcements
            if (
                announcements is not None
                and not announcements.empty
                and {"stock_code", "stock_name"}.issubset(announcements.columns)
            ):
                for code, group in announcements.groupby("stock_code"):
                    aliases[str(code)] = {
                        str(value).strip() for value in group["stock_name"].dropna().unique() if str(value).strip()
                    }
            # Output scrubbing uses the canonical full announcement table so
            # historical names (四川金顶 while the registry says ST金顶) are still
            # removed when the model emits them from prior knowledge.
            announcements_path = dataset_dir() / "announcements.parquet"
            canonical_announcements = (
                pd.read_parquet(announcements_path, columns=["stock_code", "stock_name"])
                if announcements_path.exists()
                else None
            )
            entity_masker = EntityMasker(
                codes,
                names=names,
                aliases=aliases,
                sanitize_aliases=build_alias_map(registry, canonical_announcements),
                seed=self._config.entity_mask_seed,
                style=self._config.entity_mask_style,
                safe_egress=all(
                    getattr(agent, "prompt_contract_version", None) in {
                        "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13"
                    }
                    for agent in agents
                ),
                preserve_quantities=all(
                    getattr(agent, "prompt_contract_version", None) in {"v8", "v9", "v10", "v11", "v12", "v13"}
                    for agent in agents
                ),
            )
        self._entity_masker = entity_masker

        if self._config.paper_account is not None and (
            not self._config.phase_schedule
            or self._config.mask_entities
            or len(agents) != 1
            or start_date != end_date
            or self._config.resume_state is not None
        ):
            raise ValueError("Continuous paper state requires one unmasked account day with phase scheduling")

        checkpoint_enabled = self._config.resume_state is not None or self._config.checkpoint_callback is not None
        checkpoint_contract = None
        data_fingerprint = None
        completed_days = 0
        if checkpoint_enabled:
            from traderharness.core.checkpoint import frame_digest, state_digest

            for agent in agents:
                if any(
                    not callable(getattr(agent, method, None))
                    for method in ("checkpoint_identity", "export_state", "restore_state")
                ):
                    raise ValueError(f"Agent {agent.agent_id} does not support durable checkpoints")
            checkpoint_contract = state_digest(
                {
                    "engine_contract": 1,
                    "start_date": start_date,
                    "end_date": end_date,
                    "trading_days": trading_days,
                    "initial_cash": self._config.initial_cash,
                    "mask_entities": self._config.mask_entities,
                    "entity_seed": self._config.entity_mask_seed,
                    "entity_style": self._config.entity_mask_style,
                    "profile": {
                        "class": f"{type(self._profile).__module__}.{type(self._profile).__qualname__}",
                        "state": vars(self._profile),
                    },
                    "agents": [(agent.agent_id, agent.checkpoint_identity()) for agent in agents],
                    "context": self._config.checkpoint_context,
                    **({"phase_schedule": True} if self._config.phase_schedule else {}),
                }
            )
            frames = [(f"daily:{code}", frame) for code, frame in sorted(market_data._data.items())]
            frames += [(f"minute:{code}", frame) for code, frame in sorted(market_data._5min_data.items())]
            frames += [
                ("news", self._news_manager.news),
                ("announcements", self._news_manager.announcements),
                ("dividends", self._dividend_manager._dividends),
                ("fundamentals", self._fundamentals_df),
                ("segments", self._business_segments_df),
                ("valuation", self._valuation_df),
            ]
            if self._business_segments_v13_df is not None:
                frames.append(('segments_v13', self._business_segments_v13_df))
            data_fingerprint = frame_digest(frames)
            if self._config.resume_state is not None:
                state = self._config.resume_state
                if state.get("schema") != "engine-day-v1" or state.get("contract") != checkpoint_contract:
                    raise ValueError("checkpoint configuration does not match this run")
                if state.get("data_fingerprint") != data_fingerprint:
                    raise ValueError("checkpoint data changed; restart as a new experiment")
                completed_days = state["completed_days"]
                if (
                    not isinstance(completed_days, int)
                    or not 1 <= completed_days <= len(trading_days)
                    or state["completed_date"] != trading_days[completed_days - 1]
                    or set(state["agents"]) != {agent.agent_id for agent in agents}
                ):
                    raise ValueError("invalid completed-day checkpoint")

        for agent in agents:
            portfolio = Portfolio(self._config.initial_cash)
            portfolios[agent.agent_id] = portfolio
            buses[agent.agent_id] = TradingBus(
                market_data=market_data,
                profile=self._profile,
                portfolio=portfolio,
                event_bus=self._event_bus,
            )
            buses[agent.agent_id]._entity_masker = entity_masker
            buses[agent.agent_id]._preserve_legacy_fees = getattr(agent, "prompt_contract_version", None) in {
                "v1",
                "v2",
                "v3",
                "v4",
                "v5",
                "v6",
                "v7",
            }
            buses[agent.agent_id]._preserve_legacy_bar_order = getattr(agent, "prompt_contract_version", None) in {
                "v1",
                "v2",
                "v3",
                "v4",
                "v5",
                "v6",
            }
            if self._config.paper_account is not None:
                self._config.paper_account.attach(agent, buses[agent.agent_id])
            if self._config.resume_state is not None:
                saved = self._config.resume_state["agents"][agent.agent_id]
                buses[agent.agent_id].restore_state(saved["bus"])
                agent.restore_state(saved["agent"])

        self._check_knowledge_cutoff(end_date)
        self._event_bus.emit(
            "run_start",
            start_date=start_date,
            end_date=end_date,
            total_days=len(trading_days),
        )

        cancelled = False
        agent_errors: dict[str, BaseException] = {}
        for day_idx, current_date in enumerate(trading_days):
            if day_idx < completed_days:
                continue
            if self._config.cancel_check is not None and self._config.cancel_check():
                cancelled = True
                break
            self._event_bus.emit("day_start", date=current_date)

            # Phase 1: Set date + attach news manager for all agents
            for agent in agents:
                bus = buses[agent.agent_id]
                if self._config.paper_account is not None:
                    self._config.paper_account.begin_day(
                        agent, bus, current_date, self._calendar, self._dividend_manager
                    )
                else:
                    bus._set_date(current_date)
                    bus._day_index = day_idx
                    bus._total_days = len(trading_days)
                bus._news_manager = self._news_manager
                bus._fundamentals_df = self._fundamentals_df
                bus._business_segments_df = (
                    self._business_segments_v13_df
                    if getattr(agent, 'prompt_contract_version', None) == 'v13'
                    and self._business_segments_v13_df is not None
                    else self._business_segments_df
                )
                bus._valuation_df = self._valuation_df

            # Phase 2: Corporate actions (after _set_date, before trading)
            for agent in agents:
                portfolio = portfolios[agent.agent_id]
                if self._config.paper_account is not None:
                    continue  # Account day initialization catches up corporate actions exactly once.
                actions = self._dividend_manager.process_day(current_date, portfolio)
                if actions:
                    buses[agent.agent_id]._corporate_actions_today = actions

            # Phase 3: run independent agents. Each owns a separate
            # Portfolio/TradingBus while sharing market frames by reference.
            # Execution is sequential within the day so Agent-facing tool
            # results and morning briefs stay fingerprint-stable for replay:
            # concurrent asyncio.gather previously raced on shared DataFrame
            # views and made multi-agent cassettes unreproducible.
            if self._config.phase_schedule:
                await self._run_phases(agents, buses, current_date, agent_errors)
            else:
                for agent in agents:
                    bus = buses[agent.agent_id]
                    try:
                        await agent.on_day(bus, current_date)
                    except Exception as exc:
                        logger.exception("Agent %s error on %s", agent.agent_id, current_date)
                        # Keep the first error, while independent agents continue.
                        agent_errors.setdefault(agent.agent_id, exc)

            # 日终：用收盘价记录权益
            day_equity: dict[str, dict[str, float]] = {}
            initial_cash = float(self._config.initial_cash)
            for agent in agents:
                bus = buses[agent.agent_id]
                portfolio = portfolios[agent.agent_id]
                prices: dict[str, Decimal] = {}
                for code in portfolio.positions:
                    p = bus.get_execution_price(code, "close")
                    if p:
                        prices[code] = p
                portfolio.record_equity(current_date, prices)
                equity = float(portfolio.equity_curve[-1][1])
                day_equity[agent.agent_id] = {
                    "equity": equity,
                    "return_pct": (equity - initial_cash) / initial_cash * 100 if initial_cash > 0 else 0.0,
                }

            if (
                self._config.paper_account is not None
                and not agent_errors
                and not (self._config.cancel_check and self._config.cancel_check())
            ):
                self._config.paper_account.save(operation={"type": "settlement"}, completed=True, status="waiting")

            self._event_bus.emit(
                "day_end",
                date=current_date,
                day_index=day_idx,
                total_days=len(trading_days),
                equity=day_equity,
            )
            completed_days += 1

            # A stopped/failed partial day is never promoted to a recoverable day.
            if (
                self._config.checkpoint_callback is not None
                and not agent_errors
                and not (self._config.cancel_check and self._config.cancel_check())
            ):
                self._config.checkpoint_callback(
                    {
                        "schema": "engine-day-v1",
                        "contract": checkpoint_contract,
                        "data_fingerprint": data_fingerprint,
                        "completed_days": completed_days,
                        "completed_date": current_date,
                        "agents": {
                            agent.agent_id: {"bus": buses[agent.agent_id].export_state(), "agent": agent.export_state()}
                            for agent in agents
                        },
                    }
                )

            if current_date in breakpoints_set:
                self._event_bus.emit("breakpoint_hit", date=current_date)

        self._event_bus.emit(
            "run_end",
            trading_days=completed_days,
            cancelled=cancelled,
        )

        result = EngineResult(
            trading_days=completed_days,
            start_date=start_date,
            end_date=end_date,
            data_visibility={
                "news": {"load_policy": news_load_policy},
                "announcements": {
                    "policy": self._news_manager.announcements.attrs.get(
                        "visibility_policy", "no_announcements_loaded"
                    ),
                    "legacy_date_precision_rows": self._news_manager.announcements.attrs.get(
                        "legacy_date_precision_rows", 0
                    ),
                }
            },
        )
        for agent in agents:
            portfolio = portfolios[agent.agent_id]
            bus = buses[agent.agent_id]
            agent_result = {
                "equity_curve": portfolio.equity_curve,
                "trades": bus.trade_history,
                "conditional_orders": bus.list_conditional_orders(status=None),
                "conditional_order_events": bus.conditional_order_events,
            }
            memory = getattr(agent, "_memory", None)
            if memory is not None and hasattr(memory, "audit_events"):
                agent_result["memory_events"] = memory.audit_events()
            # Include trajectory if available
            if hasattr(agent, "trajectory") and agent.trajectory:
                traj = agent.trajectory
                agent_result["trajectory"] = {
                    "days": [
                        {
                            "date": str(d.date),
                            "observation": d.observation,
                            "actions": d.actions,
                            "reward": d.reward,
                        }
                        for d in traj.day_records
                    ],
                    "steps": [
                        {
                            "date": str(s.date),
                            "step": s.step,
                            "type": s.type,
                            "data": s.data,
                        }
                        for s in traj.step_records
                    ],
                }
            exc = agent_errors.get(agent.agent_id)
            if exc is not None:
                agent_result["error"] = f"{type(exc).__name__}: {exc}"
                result.failed_agents[agent.agent_id] = agent_result["error"]
            result.agent_data[agent.agent_id] = agent_result

        if agent_errors:
            first_agent_id, first_exc = next(iter(agent_errors.items()))
            raise AgentExecutionError(
                f"{len(agent_errors)} agent(s) failed during backtest; "
                f"first failure ({first_agent_id}): {type(first_exc).__name__}: {first_exc}",
                result=result,
            ) from first_exc

        return result

    async def _run_phases(self, agents, buses, current_date, agent_errors) -> None:
        """Advance all paper agents through each stage, never concurrently."""
        streams = {}
        try:
            for agent in agents:
                try:
                    streams[agent.agent_id] = agent.iter_day(buses[agent.agent_id], current_date)
                except Exception as exc:
                    agent_errors.setdefault(agent.agent_id, exc)
            for stage in ("pre_market", "open_1", "open_2", "close_1", "close_2", "settlement"):
                for agent_id, stream in streams.items():
                    if agent_id in agent_errors:
                        continue
                    if self._config.cancel_check is not None and self._config.cancel_check():
                        return
                    try:
                        actual = await anext(stream)
                        if actual != stage:
                            raise ValueError(f"Agent phase mismatch: expected {stage}, got {actual}")
                        if self._config.paper_account is not None:
                            self._config.paper_account.save(operation={"type": "phase_completed", "phase": stage})
                    except Exception as exc:
                        logger.exception("Agent %s error in %s on %s", agent_id, stage, current_date)
                        agent_errors.setdefault(agent_id, exc)
        finally:
            for stream in streams.values():
                await stream.aclose()

    @staticmethod
    def _check_knowledge_cutoff(end_date: date) -> None:
        known_cutoffs = {
            "deepseek-chat": date(2024, 7, 1),
            "gpt-4o": date(2024, 10, 1),
            "gpt-4-turbo": date(2024, 4, 1),
            "claude-3.5-sonnet": date(2024, 4, 1),
        }
        for model, cutoff in known_cutoffs.items():
            if end_date > cutoff:
                logger.warning(
                    "LLM_KNOWLEDGE_CUTOFF_WARNING: 回测结束日 %s 超过 %s 的知识截止日 %s",
                    end_date,
                    model,
                    cutoff,
                )


# Legacy alias
MarketDataProvider = DataProvider
