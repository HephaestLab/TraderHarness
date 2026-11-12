from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from traderharness.agents.loop import AgentLoop
from traderharness.agents.tool_agent import ToolAgent
from traderharness.core.portfolio import Portfolio, PortfolioView


def context(day, version="v12"):
    return SimpleNamespace(
        portfolio=PortfolioView(Portfolio(Decimal("1000"))), initial_cash=1000,
        current_date=day, preloaded_daily={}, tool_call_cache={},
        tool_contract_version=version, _bus=None,
    )


@pytest.mark.parametrize("day, expected", [(date(2024, 3, 14), "0.05%"), (date(2023, 8, 25), "0.1%")])
def test_daily_fee_disclosure_matches_engine_schedule_without_calendar_dates(day, expected):
    brief = AgentLoop._build_morning_brief(context(day))
    assert f"卖出印花税{expected}" in brief
    assert "买卖佣金0.025%（每笔最低5元）" in brief
    assert str(day.year) not in brief
    assert "当日费用" not in AgentLoop._build_morning_brief(context(day, "v11"))


def test_new_system_prompt_does_not_override_daily_tax_with_legacy_fixed_rate(tmp_path):
    agent = ToolAgent("fee-new", "fee", SimpleNamespace(), memory_dir=str(tmp_path))
    assert "卖出佣金0.025%+印花税0.1%" not in agent._system_prompt
    assert "当日费用" in agent._system_prompt
    old = ToolAgent("fee-old", "fee", SimpleNamespace(), memory_dir=str(tmp_path), prompt_contract_version="v11")
    assert "卖出佣金0.025%+印花税0.1%" in old._system_prompt


@pytest.mark.parametrize("version", ["v5", "v6", "v7", "v8", "v9", "v10", "v11", "v12", "v13"])
def test_version_upgrade_preserves_recorded_prompt_and_tool_contracts(tmp_path, version):
    from traderharness.agents.tool_agent import CURRENT_DECISION_CARD_EXECUTION_CONTRACT, TOOL_CONTRACT_V5_PROMPT

    agent = ToolAgent(
        "recorded", "fee", SimpleNamespace(), memory_dir=str(tmp_path),
        prompt_contract_version=version, require_decision_card=True,
    )
    assert agent.prompt_contract_version == version
    assert agent._registry.contract_version == version
    assert TOOL_CONTRACT_V5_PROMPT in agent._system_prompt
    assert CURRENT_DECISION_CARD_EXECUTION_CONTRACT in agent._system_prompt
