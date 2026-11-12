from datetime import date

import pytest

from traderharness.agents.tool_agent import resolve_decision_contract
from traderharness.core.masking import DateMasker
from traderharness.tools.contracts import is_current_contract


@pytest.mark.parametrize("version", ["v5", "v6", "v7", "v8", "v9", "v10", "v11"])
def test_previous_recorded_contracts_remain_recognized(version):
    text, resolved = resolve_decision_contract(object(), version)
    assert resolved == version
    assert text.strip()
    assert is_current_contract(version)


def test_partial_calendar_text_preserves_relative_periods_and_quantities():
    masker = DateMasker(date(2024, 3, 14), strict_calendar_text=True, mask_calendar_fragments=True)
    source = "2023年度报告，2021年员工计划，3月会议，二月数据，20日均线，3个月持有，2023元。"
    actual = masker.mask_text(source)
    assert actual == "Y-1年度报告，Y-3年员工计划，[月份]会议，[月份]数据，20日均线，3个月持有，2023元。"
    assert masker.mask_text(actual) == actual
    # Explicit full periods retain their precise relative date representation.
    assert masker.mask_text("2024年3月13日，2023年12月") == "D-1，D-104所在月"
    # A previous recording and bright-mode text must not be rewritten.
    assert DateMasker(date(2024, 3, 14), strict_calendar_text=True).mask_text(source) == source
    assert DateMasker(date(2024, 3, 14), enabled=False, mask_calendar_fragments=True).mask_text(source) == source


def test_chinese_clock_text_and_day_fragments_cannot_merge_into_day_offsets():
    masker = DateMasker(date(2024, 3, 14), strict_calendar_text=True,
                        mask_calendar_fragments=True, calendar_time_text=True)
    source = "当地时间13日上午，2024年3月13日23时13分；2024年3月13日19时54分；前20日最高、持有3日。"
    assert masker.mask_text(source) == "当地时间[日期]上午，D-1 23:13；D-1 19:54；前20日最高、持有3日。"
    assert masker.mask_text("2024年3月13日23时许") == "D-1 23时许"
    assert masker.mask_text("2024-03-13 23:13") == "D-1 23:13"
    assert masker.mask_text("1999年3月14日") == "D-9132"
    old = DateMasker(date(2024, 3, 14), strict_calendar_text=True, mask_calendar_fragments=True)
    assert old.mask_text("当地时间13日上午") == "当地时间13日上午"


def test_month_day_clock_in_actual_news_remains_unambiguous():
    masker = DateMasker(date(2024, 3, 14), strict_calendar_text=True,
                        mask_calendar_fragments=True, calendar_time_text=True)
    source = "当地时间3月12日21时50分，3月13日6时30分，3月13日23时13分，3月13日23时许。"
    assert masker.mask_text(source) == "当地时间D-2 21:50，D-1 06:30，D-1 23:13，D-1 23时许。"
    assert masker.mask_text(masker.mask_text(source)) == masker.mask_text(source)
    old = DateMasker(date(2024, 3, 14), strict_calendar_text=True, mask_calendar_fragments=True)
    assert old.mask_text("3月13日23时13分") == "D-123时13分"
