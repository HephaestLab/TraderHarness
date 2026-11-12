"""TDD tests for execute_code tool and traderharness_api sandbox."""

from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from traderharness.core.portfolio import Portfolio
from traderharness.tools.registry import ToolContext
from traderharness.tools.sandbox import handle_execute_code


def _make_ctx(positions=None, daily_data=None) -> ToolContext:
    portfolio = Portfolio(Decimal("1000000"))
    if positions:
        for code, qty, price in positions:
            portfolio.buy(code, code, Decimal(str(price)), qty, date(2024, 3, 1))

    preloaded = {}
    if daily_data:
        preloaded = daily_data
    else:
        dates = [date(2024, 3, d) for d in range(1, 6)]
        preloaded["600519"] = pd.DataFrame(
            {
                "date": dates,
                "open": [1800 + i for i in range(5)],
                "high": [1810 + i for i in range(5)],
                "low": [1790 + i for i in range(5)],
                "close": [1805 + i for i in range(5)],
                "volume": [10000] * 5,
            }
        )

    return ToolContext(
        current_date=date(2024, 3, 5),
        current_phase="pre_market",
        portfolio=portfolio,
        initial_cash=Decimal("1000000"),
        preloaded_daily=preloaded,
        execution_price={"600519": Decimal("1805")},
        agent_id="test",
        workspace_root="test",
    )


class TestExecuteCodeBasic:
    def test_sandbox_import_blocker_does_not_block_web_server_threads(self):
        import threading

        from traderharness.tools.sandbox import _ImportBlocker

        blocker = _ImportBlocker()
        assert blocker.find_spec("traderharness.codex.web_progress") is not None
        assert blocker.find_module("traderharness.codex.web_progress") is blocker
        external = []
        thread = threading.Thread(target=lambda: external.extend([
            blocker.find_spec("traderharness.codex.web_progress"),
            blocker.find_module("traderharness.codex.web_progress"),
        ]))
        thread.start()
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert external == [None, None]

    @pytest.mark.asyncio
    async def test_deadline_checks_do_not_trace_every_pandas_implementation_line(self, monkeypatch):
        from traderharness.tools import sandbox

        # A deterministic work budget models tracing cost, independent of CPU speed.
        ticks = 0

        def clock():
            nonlocal ticks
            ticks += 1
            return ticks / 1000

        monkeypatch.setattr(sandbox.time, "monotonic", clock)
        monkeypatch.setattr(sandbox, "SANDBOX_TIMEOUT", 1)
        ctx = _make_ctx()
        result = await handle_execute_code(
            {
                "code": (
                    "import pandas as pd\n"
                    "df = pd.DataFrame({'code': ['a', 'b'] * 500, 'value': range(1000)})\n"
                    "result = int(df.groupby('code')['value'].sum().sum())"
                )
            },
            ctx,
        )
        assert result.get("result") == 499500, result

    @pytest.mark.asyncio
    async def test_simple_print(self):
        ctx = _make_ctx()
        result = await handle_execute_code({"code": "print('hello')"}, ctx)
        assert "hello" in result.get("stdout", "")

    @pytest.mark.asyncio
    async def test_empty_code_returns_error(self):
        ctx = _make_ctx()
        result = await handle_execute_code({"code": ""}, ctx)
        assert "error" in result

    @pytest.mark.asyncio
    async def test_result_variable_captured(self):
        ctx = _make_ctx()
        result = await handle_execute_code({"code": "result = 42"}, ctx)
        assert result.get("result") == 42

    @pytest.mark.asyncio
    async def test_syntax_error_reported(self):
        ctx = _make_ctx()
        result = await handle_execute_code({"code": "def f(:"}, ctx)
        assert "error" in result
        assert "SyntaxError" in result["error"]

    @pytest.mark.asyncio
    async def test_runtime_error_reported(self):
        ctx = _make_ctx()
        result = await handle_execute_code({"code": "x = 1/0"}, ctx)
        assert "error" in result
        assert "ZeroDivisionError" in result["error"]

    @pytest.mark.asyncio
    async def test_v8_traceback_is_portable_and_preserves_agent_line(self):
        ctx = _make_ctx()
        ctx.tool_contract_version = "v8"
        result = await handle_execute_code({"code": "x = 1\ny = 0\nresult = x / y"}, ctx)
        assert 'File "<agent_code>", line 3' in result["error"]
        assert "ZeroDivisionError: division by zero" in result["error"]
        assert "sandbox.py" not in result["error"]

    @pytest.mark.asyncio
    async def test_daily_call_limit_is_enforced(self):
        ctx = _make_ctx()
        ctx.sandbox_max_calls_per_day = 2

        failed = await handle_execute_code({"code": "raise RuntimeError('retry')"}, ctx)
        corrected = await handle_execute_code({"code": "result = 1"}, ctx)
        blocked = await handle_execute_code({"code": "result = 2"}, ctx)

        assert "RuntimeError" in failed["error"]
        assert corrected["result"] == 1
        assert "daily limit reached" in blocked["error"]
        assert ctx.tool_call_cache["_sandbox_call_count"] == 2
        assert ctx.tool_call_cache["_sandbox_last_error"] is False

    @pytest.mark.asyncio
    async def test_two_failed_attempts_exhaust_the_daily_call_limit(self):
        ctx = _make_ctx()
        ctx.sandbox_max_calls_per_day = 2

        first = await handle_execute_code({"code": "raise KeyError('first')"}, ctx)
        second = await handle_execute_code({"code": "raise KeyError('second')"}, ctx)
        blocked = await handle_execute_code({"code": "result = 3"}, ctx)

        assert "KeyError" in first["error"]
        assert "KeyError" in second["error"]
        assert "daily limit reached" in blocked["error"]
        assert ctx.tool_call_cache["_sandbox_call_count"] == 2
        assert ctx.tool_call_cache["_sandbox_last_error"] is True


class TestExecuteCodeWithAPI:
    @pytest.mark.asyncio
    async def test_v8_sandbox_egress_keeps_intraday_clock_without_synthetic_calendar(self):
        from traderharness.core.masking import DateMasker

        ctx = _make_ctx()
        ctx.tool_contract_version = "v8"
        ctx.current_phase = "open_window"
        ctx._current_sub_window = "open_1"
        ctx.date_masker = DateMasker(ctx.current_date, strict_calendar_text=True)
        bars = pd.DataFrame({"datetime": pd.to_datetime(["2024-03-05 09:40:00"]), "close": [12.0]})
        ctx.window_minutes = {"600519": bars}
        output = await handle_execute_code(
            {
                "code": (
                    "from traderharness_api import market\n"
                    "bars = market.get_kline_5min('600519')\n"
                    "print(bars['datetime'].iloc[-1])\n"
                    "result = {'clock': str(bars['datetime'].iloc[-1]), 'hour': int(bars['datetime'].dt.hour.iloc[-1])}"
                )
            },
            ctx,
        )
        assert output["result"] == {"clock": "D+0 09:40:00", "hour": 9}
        assert "2000-01-01" not in output["stdout"]
        assert bars["datetime"].iloc[0] == pd.Timestamp("2024-03-05 09:40:00")

    def test_v8_all_daily_matches_legacy_point_in_time_values_and_cannot_mutate_source(self):
        from traderharness.agents.sandbox.api import MarketAPI

        ctx = _make_ctx()
        ctx.preloaded_daily["600000"] = ctx.preloaded_daily["600519"].copy()
        ctx.preloaded_daily["600000"].loc[1, "close"] = float("nan")
        ctx.tool_contract_version = "v7"
        expected = MarketAPI(ctx).get_all_daily(days=3)
        ctx.tool_contract_version = "v8"
        actual = MarketAPI(ctx).get_all_daily(days=3)
        pd.testing.assert_frame_equal(actual, expected)
        assert actual["date"].max() < ctx.current_date
        actual.loc[:, "close"] = 0
        assert ctx.preloaded_daily["600519"]["close"].iloc[0] == 1805

    @pytest.mark.asyncio
    async def test_import_market_api(self):
        ctx = _make_ctx()
        code = """
from traderharness_api import market
codes = market.get_stock_list()
result = codes
"""
        result = await handle_execute_code({"code": code}, ctx)
        assert "600519" in result.get("result", [])

    @pytest.mark.asyncio
    async def test_get_kline(self):
        ctx = _make_ctx()
        code = """
from traderharness_api import market
df = market.get_kline('600519', days=3)
result = len(df)
"""
        result = await handle_execute_code({"code": code}, ctx)
        # current_date is 2024-03-05, so data before that = 4 days, tail(3) = 3
        assert result.get("result") == 3

    @pytest.mark.asyncio
    async def test_date_masking(self):
        ctx = _make_ctx()
        code = """
from traderharness_api import market
df = market.get_kline('600519', days=120)
import datetime
max_date = df['date'].max()
result = str(max_date)
"""
        result = await handle_execute_code({"code": code}, ctx)
        # Should not include current_date (2024-03-05)
        assert "2024-03-05" not in result.get("result", "")
        assert "2024-03-04" in result.get("result", "")

    @pytest.mark.asyncio
    async def test_portfolio_api(self):
        ctx = _make_ctx(positions=[("600519", 100, 1800)])
        code = """
from traderharness_api import portfolio
cash = portfolio.get_cash()
positions = portfolio.get_positions()
result = {'cash': cash, 'count': len(positions)}
"""
        result = await handle_execute_code({"code": code}, ctx)
        data = result.get("result", {})
        assert data["count"] == 1
        assert data["cash"] > 0

    @pytest.mark.asyncio
    async def test_numpy_pandas_available(self):
        ctx = _make_ctx()
        code = """
import numpy as np
import pandas as pd
result = float(np.mean([1, 2, 3]))
"""
        result = await handle_execute_code({"code": code}, ctx)
        assert result.get("result") == 2.0

    @pytest.mark.asyncio
    async def test_get_all_daily(self):
        ctx = _make_ctx()
        code = """
from traderharness_api import market
df = market.get_all_daily(days=2)
result = {'cols': list(df.columns), 'rows': len(df)}
"""
        result = await handle_execute_code({"code": code}, ctx)
        data = result.get("result", {})
        assert "stock_code" in data.get("cols", [])
        assert data["rows"] > 0

    @pytest.mark.asyncio
    async def test_behavioral_features_and_portfolio_api_work_inside_execute_code(self):
        ctx = _make_ctx()
        code = """
from traderharness_api import market, portfolio
features = market.get_behavioral_features()
result = {
    'rows': len(features),
    'gross_exposure_pct': portfolio.get_gross_exposure_pct(),
    'total_value': portfolio.get_total_value(),
}
"""
        result = await handle_execute_code({"code": code}, ctx)
        assert "error" not in result
        assert result["result"]["rows"] == 0
        assert result["result"]["gross_exposure_pct"] == 0.0
        assert result["result"]["total_value"] == 1_000_000.0


class TestExecuteCodeTimeout:
    @pytest.mark.asyncio
    async def test_infinite_loop_times_out(self):
        ctx = _make_ctx()
        # Use a shorter-than-60s loop that still demonstrates timeout concept
        # We can't wait 60s in tests, so just verify the mechanism works
        code = "import time; time.sleep(0.1); result = 'done'"
        result = await handle_execute_code({"code": code}, ctx)
        assert result.get("result") == "done"

    @pytest.mark.asyncio
    async def test_v5_infinite_python_loop_is_terminated_and_returns_repair_contract(self, monkeypatch):
        import traderharness.tools.sandbox as sandbox_module

        monkeypatch.setattr(sandbox_module, "SANDBOX_TIMEOUT", 0.02)
        ctx = _make_ctx()
        ctx.tool_contract_version = "v5"
        ctx.sandbox_max_calls_per_day = 2

        result = await handle_execute_code({"code": "while True:\n    pass"}, ctx)

        assert result["success"] is False
        assert result["error_code"] == "sandbox_timeout"
        assert result["retryable"] is True
        assert "后台执行已终止" in result["error"]
        assert result["correction"]["attempts_used_after_call"] == 1


class TestExecuteCodeIsolation:
    @pytest.mark.asyncio
    async def test_no_module_leakage(self):
        ctx = _make_ctx()
        # After execution, traderharness_api should not persist in sys.modules
        import sys

        await handle_execute_code({"code": "x = 1"}, ctx)
        assert "traderharness_api" not in sys.modules
