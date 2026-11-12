from datetime import date
from decimal import Decimal

from traderharness.core.engine import EngineResult
from traderharness.core.entity_masking import EntityMasker
from traderharness.run_results import build_result_document


def test_result_persists_visibility_policy_without_rewriting_config_or_artifacts():
    metadata = {"announcements": {"policy": "announcement_available_at_v1", "legacy_date_precision_rows": 7}}
    result = EngineResult(start_date=date(2024, 3, 4), end_date=date(2024, 3, 4), data_visibility=metadata)
    config = {"mask_dates": True}
    document = build_result_document(result, initial_cash=Decimal("1000000"), config=config)
    assert document["metadata"]["data_visibility"] == metadata
    assert config == {"mask_dates": True}


def test_build_result_document_includes_metrics_behavior_and_benchmark():
    result = EngineResult(
        trading_days=2,
        start_date=date(2024, 3, 4),
        end_date=date(2024, 3, 5),
        agent_data={
            "agent": {
                "equity_curve": [
                    (date(2024, 3, 4), Decimal("1000000")),
                    (date(2024, 3, 5), Decimal("1010000")),
                ],
                "trades": [
                    {
                        "date": date(2024, 3, 4),
                        "action": "buy",
                        "stock_code": "600001",
                        "quantity": 100,
                        "price": 10,
                    }
                ],
                "trajectory": {
                    "steps": [
                        {
                            "date": "2024-03-04",
                            "type": "tool_call",
                            "data": {"name": "get_kline"},
                        },
                        {
                            "date": "2024-03-04",
                            "type": "llm_exchange",
                            "data": {
                                "response": {
                                    "_usage": {
                                        "prompt_tokens": 100,
                                        "completion_tokens": 20,
                                        "total_tokens": 120,
                                    }
                                }
                            },
                        },
                    ]
                },
            }
        },
    )
    benchmark = [
        (date(2024, 3, 4), Decimal("1000000")),
        (date(2024, 3, 5), Decimal("1005000")),
    ]

    document = build_result_document(
        result,
        initial_cash=Decimal("1000000"),
        config={"mask_entities": True},
        benchmark_curve=benchmark,
    )

    agent = document["agent_data"]["agent"]
    assert agent["metrics"]["total_return_pct"] == 1.0
    assert agent["metrics"]["total_trades"] == 1
    assert agent["behavior"]["total_buy_count"] == 1
    assert agent["vs_benchmark"]["benchmark_return_pct"] == 0.5
    assert document["benchmark"]["name"] == "CSI 300"
    assert agent["usage"]["llm_total_tokens"] == 120
    assert document["usage"]["llm_total_tokens"] == 120


def test_result_document_sanitizes_legacy_memory_payload_without_masking_timeline_dates():
    result = EngineResult(
        trading_days=1,
        start_date=date(2024, 3, 5),
        end_date=date(2024, 3, 5),
        agent_data={
            "agent": {
                "equity_curve": [(date(2024, 3, 5), Decimal("1000000"))],
                "trades": [],
                "memory_events": [
                    {
                        "event": "remember",
                        "date": "2024-03-05",
                        "content": "2024-03-04 贵州茅台与中国平安进入观察列表",
                    }
                ],
                "trajectory": {
                    "steps": [
                        {
                            "date": "2024-03-05",
                            "type": "assistant",
                            "data": {"content": "2024-03-04 中国平安值得研究"},
                        }
                    ]
                },
            }
        },
    )
    masker = EntityMasker(
        ["600519", "600000"],
        names={"600519": "贵州茅台", "600000": "浦发银行"},
        sanitize_aliases={"601318": ["中国平安"]},
        seed=1,
    )

    document = build_result_document(
        result,
        initial_cash=Decimal("1000000"),
        config={"mask_dates": True, "mask_entities": True},
        entity_masker=masker,
    )

    agent = document["agent_data"]["agent"]
    assert agent["memory_events"][0]["date"] == "2024-03-05"
    assert agent["trajectory"]["steps"][0]["date"] == "2024-03-05"
    visible = str(agent["memory_events"]) + str(agent["trajectory"])
    assert "2024-03-04" not in visible
    assert "贵州茅台" not in visible
    assert "中国平安" not in visible
    assert "外部公司" in visible


def test_v8_result_masks_each_record_relative_to_its_observation_day():
    result = EngineResult(
        trading_days=2,
        start_date=date(2024, 3, 14),
        end_date=date(2024, 3, 15),
        agent_data={
            "agent": {
                "equity_curve": [(date(2024, 3, 14), Decimal("100")), (date(2024, 3, 15), Decimal("100"))],
                "trades": [],
                "trajectory": {
                    "steps": [
                        {"date": "2024-03-14", "type": "tool_result", "data": {"content": "2024-03-13 14日讯"}},
                        {"date": "2024-03-15", "type": "tool_result", "data": {"content": "D-1 13日至14日"}},
                    ]
                },
            }
        },
    )
    document = build_result_document(
        result, initial_cash=Decimal("100"), config={"mask_dates": True, "prompt_contract_version": "v8"}
    )
    steps = document["agent_data"]["agent"]["trajectory"]["steps"]
    assert steps[0]["data"]["content"] == "D-1 [日期]讯"
    assert steps[1]["data"]["content"] == "D-1 [日期区间]"
    assert steps[0]["date"] == "2024-03-14"


def test_new_behavior_uses_observed_marked_holdings_not_future_close_as_entry_denominator():
    result = EngineResult(
        trading_days=1,
        start_date=date(2024, 3, 14),
        end_date=date(2024, 3, 14),
        agent_data={
            "agent": {
                "equity_curve": [(date(2024, 3, 14), Decimal("90"))],
                "trades": [],
                "trajectory": {
                    "steps": [
                        {
                            "date": "2024-03-14",
                            "type": "tool_call",
                            "data": {
                                "name": "get_portfolio",
                                "result": {
                                    "cash": 75,
                                    "total_value": 100,
                                    "position_count": 1,
                                    "positions": [{"stock_code": "X", "market_value": 25}],
                                },
                            },
                        }
                    ]
                },
            }
        },
    )
    document = build_result_document(result, initial_cash=Decimal("100"), config={"metrics_contract_version": 2})
    behavior = document["agent_data"]["agent"]["behavior"]
    assert behavior["max_observed_position_pct"] == 25.0
    assert behavior["portfolio_snapshot_count"] == 1
    assert "max_single_position_pct" not in behavior
