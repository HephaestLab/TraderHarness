"""Wide footer ranges never force a rewrite of proven unrelated canonical segments."""
import pandas as pd
import pyarrow.parquet as pq
import pytest

from traderharness.data.minute_storage import select_files
from traderharness.data.writers import Min5PartitionWriter


def frame(codes, days=None):
    result = pd.DataFrame(dict(stock_code=codes, open=10., high=10., low=10., close=10.,
                               volume=100., amount=1000., data_source='sina', quality_version=2))
    result['date'] = pd.to_datetime(days or ['2026-09-14'] * len(codes))
    result['datetime'] = result.date + pd.Timedelta(hours=9, minutes=35)
    return result


def test_two_column_presence_scan_prunes_false_positive_footer_without_reading_prices(tmp_path, monkeypatch):
    path = tmp_path / 'wide.parquet'
    frame(['000001', '600519']).to_parquet(path, index=False)
    scans = []
    original = pq.ParquetFile.iter_batches

    def scan(source, *args, **kwargs):
        scans.append(kwargs.get('columns'))
        assert kwargs.get('batch_size') <= 65536 and kwargs.get('use_threads') is False
        return original(source, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, 'iter_batches', scan)
    selected = select_files([path], keys={('300750', '2026-09-14')}, normalize_legacy=True)
    assert selected.affected == [] and selected.untouched == [path]
    assert selected.rows_before == selected.untouched_rows == 2
    assert scans and all(set(columns) == {'stock_code', 'datetime'} for columns in scans)


def test_presence_checks_exact_code_date_pairs_including_generator_scope(tmp_path):
    path = tmp_path / 'crossed.parquet'
    frame(['000001', '000002'], ['2026-09-15', '2026-09-14']).to_parquet(path, index=False)
    keys = ((code, day) for code, day in [('000001', '2026-09-14'), ('000002', '2026-09-15')])
    assert select_files([path], keys=keys).untouched == [path]


def test_presence_finds_target_after_first_bounded_batch(tmp_path):
    path = tmp_path / 'late.parquet'
    frame(['000001'] * 65536 + ['300750']).to_parquet(path, index=False)
    assert select_files([path], keys={('300750', '2026-09-14')}).affected == [path]


@pytest.mark.parametrize('legacy', [True, False])
def test_legacy_or_missing_statistics_remain_conservative(tmp_path, legacy):
    path = tmp_path / 'unproven.parquet'
    rows = frame(['000001', '600519'])
    if legacy:
        rows = rows.drop(columns=['data_source', 'quality_version'])
    rows.to_parquet(path, index=False, write_statistics=legacy)
    assert select_files([path], keys={('300750', '2026-09-14')}, normalize_legacy=True).affected == [path]


def test_whole_day_repair_retains_unrelated_wide_range_file_bytes(tmp_path):
    root = tmp_path / '5min_clean'
    year = root / 'year=2026'
    year.mkdir(parents=True)
    other, target = year / 'wide.parquet', year / 'target.parquet'
    frame(['000001', '600519']).to_parquet(other, index=False)
    frame(['300750']).to_parquet(target, index=False)
    original = other.read_bytes()
    incoming = tmp_path / 'incoming.parquet'
    frame(['300750']).assign(close=10.01, high=10.01).to_parquet(incoming, index=False)
    progress = []
    result = Min5PartitionWriter(root).replace_days([incoming], {('300750', '2026-09-14')},
                                                   progress=lambda **values: progress.append(values))
    assert other.read_bytes() == original
    assert result.rows_before == result.rows_after == 3
    assert any(item.get('merge_rewritten_files') == 1 and item.get('merge_retained_files') == 1 for item in progress)


def test_failed_presence_read_does_not_authorize_excluding_file(tmp_path, monkeypatch):
    path = tmp_path / 'wide.parquet'
    frame(['000001', '600519']).to_parquet(path, index=False)
    monkeypatch.setattr(pq.ParquetFile, 'iter_batches', lambda *a, **kw: (_ for _ in ()).throw(OSError('read failed')))
    assert select_files([path], keys={('300750', '2026-09-14')}).affected == [path]


def test_cancellation_during_presence_scan_propagates(tmp_path):
    from traderharness.data.errors import CancelledError

    path = tmp_path / 'wide.parquet'
    frame(['000001', '600519']).to_parquet(path, index=False)
    calls = []

    def checkpoint():
        calls.append(1)
        if len(calls) > 1:
            raise CancelledError()

    with pytest.raises(CancelledError):
        select_files([path], keys={('300750', '2026-09-14')}, checkpoint=checkpoint)


def test_timezone_ambiguity_keeps_segment_conservatively(tmp_path):
    path = tmp_path / 'zoned.parquet'
    rows = frame(['000001', '600519'])
    rows['datetime'] = rows.datetime.dt.tz_localize('Asia/Shanghai')
    rows.to_parquet(path, index=False)
    assert select_files([path], keys={('300750', '2026-09-14')}).affected == [path]
