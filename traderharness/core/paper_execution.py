"""Wall-clock checks for simulated live orders, at the sole matching boundary."""

from datetime import datetime, time, timedelta, timezone
from decimal import Decimal

import pandas as pd

MARKET_TIMEZONE = timezone(timedelta(hours=8))
DECISION_STARTS = {"open_1": time(9, 35), "open_2": time(9, 55), "close_1": time(14, 35), "close_2": time(14, 55)}
DECISION_ENDS = {"open_1": time(9, 50), "open_2": time(10), "close_1": time(14, 50), "close_2": time(15)}


class PaperDecisionDeadlineError(RuntimeError):
    """The environment advances after an unanswered live decision window."""


class PaperExecutionPolicy:
    def __init__(self, now=None):
        self.now = now or (lambda: datetime.now(MARKET_TIMEZONE))

    def expired(self, session_date, phase):
        now = self.now().astimezone(MARKET_TIMEZONE)
        return now.date() != session_date or now.time() >= DECISION_ENDS.get(phase, time(9, 30))

    def validate(self, bus, code, window, conditional_time=None):
        now = self.now().astimezone(MARKET_TIMEZONE)
        clock = now.time()
        allowed = (
            (time(9, 35) <= clock < time(11, 30) or time(13, 5) <= clock < time(15))
            if conditional_time is not None
            else DECISION_STARTS.get(window, time.max) <= clock < DECISION_ENDS.get(window, time.min)
        )
        if now.date() != bus.current_date or not allowed:
            return {
                "success": False,
                "error": "当前决策窗口已结束，迟到的指令不会按旧价格成交",
                "error_code": "paper_window_expired",
                "retryable": False,
            }
        bars = bus.get_5min_bars(code)
        cutoff = now.replace(tzinfo=None, minute=now.minute // 5 * 5, second=0, microsecond=0)
        latest = bars[pd.to_datetime(bars["datetime"]) == cutoff] if not bars.empty else bars
        stale = latest.empty
        if conditional_time is not None:
            timestamp = pd.Timestamp(conditional_time)
            if timestamp.tzinfo is not None:
                timestamp = timestamp.tz_convert(MARKET_TIMEZONE).tz_localize(None)
            stale |= timestamp != pd.Timestamp(cutoff)
        if stale:
            return {
                "success": False,
                "error": "缺少当前完整五分钟报价，不能回填历史价格",
                "error_code": "stale_paper_quote",
                "retryable": False,
            }
        price = Decimal(str(latest.iloc[-1]["close"]))
        if not price.is_finite() or price <= 0:
            return {"success": False, "error": "当前报价无效", "error_code": "stale_paper_quote", "retryable": False}
        return {
            "success": True,
            "price": price.quantize(Decimal("0.01")),
            "submitted_at": now,
            "quote_as_of": cutoff.replace(tzinfo=MARKET_TIMEZONE).isoformat(),
        }
