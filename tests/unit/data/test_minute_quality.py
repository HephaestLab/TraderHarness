from datetime import date

import pandas as pd
import pytest

from traderharness.data.minute_quality import validate_minute_shard


def one_bar(**changes):
    # Source precision regression from the retained, unadjusted TDX wire sample.
    row = dict(
        stock_code="600519",
        datetime="2026-09-14 13:40",
        open=1277.86,
        high=1278.54,
        low=1277.32,
        close=1278.25,
        volume=15800,
        amount=20093376.0,
    )
    row.update(changes)
    frame = pd.DataFrame([row])
    anchor = frame.drop(columns="datetime").assign(date=date(2026, 9, 14))
    return frame, anchor


def test_only_tdx_accepts_wire_volume_precision_without_changing_values():
    frame, anchor = one_bar()
    for source in (None, "sina", "baostock"):
        with pytest.raises(ValueError, match="量额|VWAP"):
            validate_minute_shard(frame, anchor, "600519", date(2026, 9, 14), date(2026, 9, 14), source=source)
    clean, quality = validate_minute_shard(frame, anchor, "600519", date(2026, 9, 14), date(2026, 9, 14), source="tdx")
    assert clean.iloc[0].volume == 15800 and clean.iloc[0].amount == 20093376
    assert quality["version"] >= 2 and quality["bar_price_volume_checked"] is True


def test_known_nonprecision_extreme_error_rejected_even_for_tdx():
    frame, anchor = one_bar(open=38.23, high=38.25, low=38.16, close=38.17, volume=1734500, amount=66111516.0)
    with pytest.raises(ValueError, match="量额|VWAP"):
        validate_minute_shard(frame, anchor, "600519", date(2026, 9, 14), date(2026, 9, 14), source="tdx")


def test_daily_reconciliation_does_not_hide_opposite_bar_amount_errors():
    frame, anchor = one_bar(open=10, high=10, low=10, close=10, volume=100, amount=1000)
    frame = pd.concat([frame, frame.assign(datetime="2026-09-14 13:45")], ignore_index=True)
    frame["amount"] = [1500, 500]
    anchor["volume"], anchor["amount"] = 200, 2000
    with pytest.raises(ValueError, match="量额|VWAP"):
        validate_minute_shard(frame, anchor, "600519", date(2026, 9, 14), date(2026, 9, 14))
