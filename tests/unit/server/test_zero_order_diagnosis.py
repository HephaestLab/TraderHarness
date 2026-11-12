from traderharness.result_analysis import zero_order_diagnosis


def test_empty_business_records_explain_missing_evidence_not_matching_failure():
    tools = [
        {
            "name": "get_business_segments",
            "phase": "pre_market",
            "args": {},
            "result": {"segments": [{"name": "", "revenue_pct": None}]},
        },
        {
            "name": "complete_phase",
            "phase": "open_window",
            "args": {"decision": "monitor"},
            "result": {"success": True},
        },
    ]
    result = zero_order_diagnosis(tools, [])
    assert result["order_attempts"] == 0
    assert result["business_unavailable"] == 1
    assert result["intraday_research_calls"] == 0
    assert result["evidence_status"] == "recorded_calls"


def test_no_trade_does_not_mean_no_order_or_failed_execution():
    result = zero_order_diagnosis(
        [{"name": "place_order", "phase": "open_window", "args": {}, "result": {"success": False}}], []
    )
    assert result["order_attempts"] == 1
    assert result["rejected_orders"] == 1
    assert zero_order_diagnosis([], [])["evidence_status"] == "missing"
    assert zero_order_diagnosis([], [{"quantity": 100}]) is None
