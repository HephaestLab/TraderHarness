from datetime import date

from traderharness.core.entity_masking import EntityMasker
from traderharness.core.masking import DateMasker


def test_six_digit_quantities_are_not_stock_codes_but_bare_tickers_still_are():
    masker = EntityMasker(["600000", "601216"], style="opaque", safe_egress=True, preserve_quantities=True)
    text = "现金 601216.32 元，金额600000，持有600000股，标的601216，600000.SH，¥600000。"
    result = masker.mask_text(text)
    assert "现金 601216.32 元" in result
    assert "金额600000" in result and "持有600000股" in result and "¥600000。" in result
    assert f"标的{masker.mask_code('601216')}" in result
    assert f"{masker.mask_code('600000')}.SH" in result
    assert masker.mask_text(result) == result
    legacy = EntityMasker(["601216"], style="opaque", safe_egress=True)
    assert "601216.32" not in legacy.mask_text("现金601216.32")


def test_fragment_dates_are_removed_without_rewriting_strategy_horizons():
    masker = DateMasker(date(2024, 3, 14), strict_calendar_text=True)
    result = masker.mask_text("财联社14日讯，13日至14日举行，周四发布。20日均线、连续20日、前20日最高价。")
    assert "14日讯" not in result and "13日至14日" not in result and "周四" not in result
    assert "20日均线、连续20日、前20日最高价" in result
    assert DateMasker(date(2024, 3, 14)).mask_text("14日讯，周四") == "14日讯，周四"
