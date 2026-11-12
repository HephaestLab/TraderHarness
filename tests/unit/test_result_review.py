from traderharness.result_review import build_review_pack


def test_no_drawdown_does_not_invent_a_trough_or_recovery():
    for values in ([100_000, 102_000, 103_000], [100_000, 100_000, 100_000]):
        document = {"config": {"initial_cash": 100_000}, "agent_data": {"a": {
            "equity_curve": [[f"2024-03-0{index + 4}", value] for index, value in enumerate(values)],
        }}}
        attribution = build_review_pack(document)["agents"]["a"]["equity_attribution"]
        assert attribution["max_drawdown"] is None
        assert len(attribution["best_days"]) == 3
        assert len(attribution["worst_days"]) == 3


def test_unknown_initial_cash_uses_observed_peak_for_drawdown():
    document = {"agent_data": {"a": {"equity_curve": [
        ["2024-03-04", 100_000], ["2024-03-05", 90_000], ["2024-03-06", 105_000],
    ]}}}
    attribution = build_review_pack(document)["agents"]["a"]["equity_attribution"]
    assert attribution["max_drawdown"] == {
        "peak_date": "2024-03-04", "trough_date": "2024-03-05", "recovery_date": "2024-03-06",
        "peak_equity": 100_000, "trough_equity": 90_000, "drawdown_pct": -10,
    }


def test_review_pack_keeps_exact_phase_messages_without_repeated_history_copies():
    import copy

    brief = {"role": "user", "content": "D+0 晨报：cond-0001 < 10；现金100000。"}
    observation = {"role": "tool", "tool_call_id": "call-1", "content": '{"price": 10}'}
    document = {
        "config": {"initial_cash": 100_000},
        "agent_data": {"a": {"equity_curve": [], "trajectory": {"steps": [
            {"date": "2024-03-14", "step": 1, "type": "llm_exchange", "data": {
                "phase": "pre_market", "messages": [brief], "response": {"content": "research"},
            }},
            {"date": "2024-03-14", "step": 3, "type": "llm_exchange", "data": {
                "phase": "pre_market", "messages": [brief, observation], "response": {"content": "done"},
            }},
        ]}}},
    }
    before = copy.deepcopy(document)
    pack = build_review_pack(document)
    agent = pack["agents"]["a"]
    first, second = agent["observations"]
    assert first["message_ids"][0] == second["message_ids"][0]
    assert len(agent["observation_messages"]) == 2
    assert agent["observation_messages"][first["message_ids"][0]] == brief
    assert agent["observation_messages"][second["message_ids"][1]] == observation
    assert agent["evidence_index"][first["message_ids"][0]]["kind"] == "observed_message"
    assert first["step"] == 1 and second["step"] == 3
    assert agent["observation_coverage"] == {"recorded_exchanges": 2, "unique_messages": 2,
                                           "missing_message_exchanges": 0}
    assert document == before


def test_terminal_tool_prepared_text_is_not_claimed_as_delivered():
    visible = {"role": "tool", "tool_call_id": "quote", "content": '{"price": 10}'}
    document = {"agent_data": {"a": {"trajectory": {"steps": [
        {"date": "2024-03-14", "step": 1, "type": "tool_call", "data": {
            "id": "quote", "name": "get_stock_price", "result": {"price": 10},
            "displayed_content": visible["content"],
        }},
        {"date": "2024-03-14", "step": 2, "type": "llm_exchange", "data": {"messages": [visible]}},
        {"date": "2024-03-14", "step": 3, "type": "tool_call", "data": {
            "id": "last", "name": "finish_day", "result": {"success": True},
            "displayed_content": '{"success": true}',
        }},
    ]}}}}
    evidence = build_review_pack(document)["agents"]["a"]["evidence_index"]
    tools = [item["data"] for item in evidence.values() if item["kind"] == "tool"]
    assert tools[0]["visibility"] == "exact_displayed_content"
    assert tools[0]["observed_message_ids"]
    assert tools[1]["visibility"] == "prepared_content_delivery_not_evidenced"
    assert tools[1]["observed_message_ids"] == []


def test_review_pack_keeps_trade_linkage_and_marks_realized_attribution_boundary():
    document = {
        "status": "done",
        "start_date": "2024-03-04",
        "end_date": "2024-03-05",
        "trading_days": 2,
        "config": {
            "initial_cash": 100_000,
            "agent_cards": {
                "agent-a": {
                    "id": "agent-a",
                    "name": "Agent A",
                    "persona": "Buy only with a volume breakout and a structural stop.",
                }
            },
        },
        "agent_data": {
            "agent-a": {
                "equity_curve": [["2024-03-04", 101_000], ["2024-03-05", 98_000]],
                "metrics": {"total_return_pct": -2.0, "max_drawdown_pct": 2.97},
                "behavior": {"total_buy_count": 1},
                "trades": [
                    {
                        "trade_date": "2024-03-04",
                        "stock_code": "公司-001",
                        "action": "buy",
                        "price": 10,
                        "quantity": 1000,
                        "amount": 10_000,
                        "signal_reasoning": "volume breakout",
                    }
                ],
                "trajectory": {
                    "steps": [
                        {
                            "date": "2024-03-04",
                            "step": 1,
                            "type": "assistant",
                            "data": {
                                "phase": "open_window",
                                "content": "Breakout confirmed; stop below the range.",
                            },
                        },
                        {
                            "date": "2024-03-04",
                            "step": 2,
                            "type": "tool_call",
                            "data": {
                                "name": "place_order",
                                "args": {
                                    "stock_code": "公司-001",
                                    "action": "buy",
                                    "quantity": 1000,
                                },
                                "result": {"success": True, "price": 10, "quantity": 1000},
                            },
                        },
                    ]
                },
            }
        },
        "benchmark": {"name": "CSI 300", "equity_curve": []},
    }

    pack = build_review_pack(document, source_file="result.json")

    agent = pack["agents"]["agent-a"]
    assert agent["agent_card_source"] == "result.config.agent_cards"
    assert agent["trade_reviews"][0]["decisions"][0]["content"].startswith("Breakout")
    assert agent["trade_reviews"][0]["order_tool"]["name"] == "place_order"
    assert agent["security_attribution"][0]["status"] == "open"
    assert pack["evidence_boundaries"]["security_pnl"] == "realized_only"
