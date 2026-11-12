"""Tests for ToolRegistry."""

from datetime import date
from decimal import Decimal

import pytest

from traderharness.core.masking import DateMasker
from traderharness.core.portfolio import Portfolio
from traderharness.tools.registry import ToolContext, ToolDefinition, ToolRegistry


async def _dummy_handler(params: dict, ctx) -> dict:
    return {"result": "ok", **params}


def _make_ctx() -> ToolContext:
    return ToolContext(
        current_date=date(2024, 3, 4),
        current_phase="pre_market",
        portfolio=Portfolio(initial_cash=Decimal("1000000")),
        initial_cash=Decimal("1000000"),
    )


class TestToolRegistry:
    def test_register_and_get(self):
        reg = ToolRegistry()
        tool = ToolDefinition(name="test", description="A test", parameters={}, handler=_dummy_handler)
        reg.register(tool)
        assert reg.get_tool("test") is not None
        assert "test" in reg

    def test_get_openai_tools_schema(self):
        reg = ToolRegistry()
        reg.register(ToolDefinition(name="get_kline", description="Get K-line",
                                    parameters={"type": "object", "properties": {}}, handler=_dummy_handler))
        schemas = reg.get_openai_tools_schema()
        assert len(schemas) == 1
        assert schemas[0]["function"]["name"] == "get_kline"

    def test_exclude_tools(self):
        reg = ToolRegistry()
        reg.register(ToolDefinition(name="a", description="", parameters={}, handler=_dummy_handler))
        reg.register(ToolDefinition(name="b", description="", parameters={}, handler=_dummy_handler))
        schemas = reg.get_openai_tools_schema(exclude={"b"})
        names = [s["function"]["name"] for s in schemas]
        assert "a" in names
        assert "b" not in names

    @pytest.mark.asyncio
    async def test_execute(self):
        reg = ToolRegistry()
        reg.register(ToolDefinition(name="echo", description="", parameters={}, handler=_dummy_handler))
        ctx = _make_ctx()
        result = await reg.execute("echo", {"msg": "hi"}, ctx)
        assert result["msg"] == "hi"

    @pytest.mark.asyncio
    async def test_execute_unknown_tool(self):
        reg = ToolRegistry()
        ctx = _make_ctx()
        result = await reg.execute("unknown", {}, ctx)
        assert "error" in result

    @pytest.mark.asyncio
    async def test_execute_masks_dates_embedded_in_free_text(self):
        async def news_handler(params, ctx):
            return {"content": "会议将于2024年3月5日召开"}

        reg = ToolRegistry()
        reg.register(ToolDefinition(name="news", description="", parameters={}, handler=news_handler))
        ctx = _make_ctx()
        ctx.date_masker = DateMasker(anchor=date(2024, 3, 4))

        result = await reg.execute("news", {}, ctx)

        assert result["content"] == "会议将于D+1召开"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy,expected", [("exact_v1", "688041.SH"), ("unmasked_exchange_suffix_v2", "688041")])
    async def test_resolution_uses_internal_copy_and_preserves_visible_audit(self, monkeypatch, policy, expected):
        import pandas as pd

        import traderharness.tools.registry as registry_module

        seen = {}
        async def handler(params, ctx):
            seen["handler"] = dict(params)
            return {"stock_code": params["stock_code"]}
        async def executor(name, params, ctx, execute):
            seen["executor"] = dict(params)
            return await execute()
        def evidence(name, params, result, ctx):
            seen["evidence"] = dict(params)
            return result
        monkeypatch.setattr(registry_module, "attach_evidence", evidence)
        ctx = _make_ctx()
        ctx.security_resolution_policy = policy
        ctx.preloaded_daily = {"688041": pd.DataFrame()}
        ctx.tool_executor = executor
        reg = ToolRegistry()
        reg.register(ToolDefinition(name="echo", description="", parameters={}, handler=handler))
        arguments = {"stock_code": "688041.SH", "literal": "keep 688041.SH"}

        result = await reg.execute("echo", arguments, ctx)

        assert result["stock_code"] == expected
        assert seen["handler"] == {**arguments, "stock_code": expected}
        assert seen["executor"] == arguments == seen["evidence"]
        assert arguments == {"stock_code": "688041.SH", "literal": "keep 688041.SH"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("style", ["opaque", "permutation"])
    async def test_suffix_policy_preserves_native_masked_registry_boundary(self, style):
        import pandas as pd

        from traderharness.core.entity_masking import EntityMasker

        ctx = _make_ctx()
        ctx.entity_masker = EntityMasker(["688041", "688981"], style=style, seed=7)
        ctx.preloaded_daily = {"688041": pd.DataFrame(), "688981": pd.DataFrame()}
        reg = ToolRegistry()
        reg.register(ToolDefinition(name="echo", description="", parameters={}, handler=_dummy_handler))
        for code in ("688041.SH", ctx.entity_masker.mask_code("688041")):
            ctx.security_resolution_policy = "exact_v1"
            legacy = await reg.execute("echo", {"stock_code": code}, ctx)
            ctx.security_resolution_policy = "unmasked_exchange_suffix_v2"
            assert await reg.execute("echo", {"stock_code": code}, ctx) == legacy
