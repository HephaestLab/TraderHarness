from datetime import date

import pandas as pd

from traderharness.data.daily_pipeline import DailyPipeline


def _bars():
    return pd.DataFrame([
        dict(stock_code="000001", date=pd.Timestamp(f"2024-01-{day:02}"), open=10., high=11., low=9.,
             close=10., volume=1000., amount=10000., custom_note=f"preserve-{day}")
        for day in (2, 3, 4)
    ])


def test_archive_prepass_repairs_only_invalid_existing_rows_and_preserves_metadata(tmp_path):
    original = _bars()
    original.loc[1, "amount"] = float("nan")
    original.to_parquet(tmp_path / "daily.parquet")

    class Archive:
        historical_prefill = True

        def iter_frames(self, codes, start, end):
            assert codes == ["000001"]
            incoming = _bars().drop(columns="custom_note")
            incoming.loc[0, ["open", "high", "low", "close", "amount"]] *= 2
            incoming.attrs["raw_response"] = {"zip_sha256": "test-proof"}
            yield "000001", incoming, None

    result = DailyPipeline(tmp_path, providers={"archive": Archive()}).prefill_existing(
        ["000001"], date(2024, 1, 1), date(2024, 3, 1)
    )
    delta = pd.concat([pd.read_parquet(path) for path in result.paths])
    assert len(delta) == result.rows == 1
    assert delta.iloc[0].date == pd.Timestamp("2024-01-03")
    assert delta.iloc[0].amount == 10000
    assert delta.iloc[0].custom_note == "preserve-3"
    pd.testing.assert_frame_equal(pd.read_parquet(tmp_path / "daily.parquet"), original)


def test_archive_prepass_missing_or_invalid_source_rows_stay_unresolved(tmp_path):
    original = _bars()
    original["amount"] = float("nan")
    original.to_parquet(tmp_path / "daily.parquet")

    class Archive:
        historical_prefill = True

        def iter_frames(self, codes, start, end):
            value = _bars().iloc[:2].copy()
            value.loc[1, "volume"] = 1  # Structurally finite, economically impossible.
            yield "000001", value, None

    result = DailyPipeline(tmp_path, providers={"archive": Archive()}).prefill_existing(
        [], date(2024, 1, 1), date(2024, 3, 1)
    )
    assert result.rows == 1
    assert result.failures and result.failures[0]["unresolved_rows"] == 2
    assert list(pd.concat([pd.read_parquet(p) for p in result.paths]).date) == [pd.Timestamp("2024-01-02")]


def test_archive_prepass_reports_omitted_codes_and_does_not_count_duplicate_yields(tmp_path):
    original = pd.concat([_bars(), _bars().assign(stock_code="000002")], ignore_index=True)
    original["amount"] = float("nan")
    original.to_parquet(tmp_path / "daily.parquet")

    class Archive:
        historical_prefill = True

        def iter_frames(self, codes, start, end):
            yield "000001", _bars(), None
            yield "000001", _bars(), None

    result = DailyPipeline(tmp_path, providers={"archive": Archive()}).prefill_existing(
        [], date(2024, 1, 1), date(2024, 3, 1)
    )
    assert result.rows == 3
    assert len(result.paths) == 1
    assert any(failure.get("code") == "000002" and failure.get("unresolved_rows") == 3
               for failure in result.failures)


def test_small_selected_repair_skips_real_full_market_download(tmp_path, monkeypatch):
    from traderharness.data.daily_archive import TdxDailyArchiveSource

    original = _bars()
    original.loc[1, "amount"] = float("nan")
    original.to_parquet(tmp_path / "daily.parquet")
    archive = TdxDailyArchiveSource(tmp_path)

    def forbidden(*args, **kwargs):
        raise AssertionError("small selection must not download the market ZIP")

    monkeypatch.setattr(archive, "iter_frames", forbidden)
    result = DailyPipeline(tmp_path, providers={"archive": archive}).prefill_existing(
        ["000001"], date(2024, 1, 1), date(2024, 3, 1)
    )
    assert not result.paths and not result.failures
    pd.testing.assert_frame_equal(pd.read_parquet(tmp_path / "daily.parquet"), original)
