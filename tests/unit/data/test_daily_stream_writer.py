from pathlib import Path

import pandas as pd
import pytest

from traderharness.data.errors import CancelledError
from traderharness.data.writers import DailyWriter


def test_daily_files_merge_preserves_unmodified_columns_and_is_idempotent(tmp_path, monkeypatch):
    path = tmp_path / "daily.parquet"
    pd.DataFrame(dict(stock_code=["000001", "000002"], date=pd.to_datetime(["2024-01-02"] * 2),
                      close=[10., 20.], label=["one", "two"])).to_parquet(path, index=False)
    delta = tmp_path / "repair.parquet"
    pd.DataFrame(dict(stock_code=["000001", "000003"], date=pd.to_datetime(["2024-01-02"] * 2),
                      close=[11., 30.])).to_parquet(delta, index=False)
    monkeypatch.setattr(pd, "read_parquet", lambda *a, **k: pytest.fail("merge_files must not load into pandas"))
    writer = DailyWriter(path)
    assert writer.merge_files([delta]).rows_added == 1
    assert writer.merge_files([delta]).rows_added == 0
    import pyarrow.parquet as pq

    saved = pq.read_table(path).to_pandas().sort_values("stock_code")
    assert saved.close.tolist() == [11., 20., 30.]
    assert saved.label.iloc[:2].tolist() == ["one", "two"]
    assert pd.isna(saved.label.iloc[2])


@pytest.mark.parametrize("failure", ["cancel", "replace"])
def test_daily_files_merge_failure_before_commit_preserves_original(tmp_path, monkeypatch, failure):
    path = tmp_path / "daily.parquet"
    base = pd.DataFrame(dict(stock_code=["000001"], date=pd.to_datetime(["2024-01-02"]), close=[10.]))
    base.to_parquet(path, index=False)
    before = path.read_bytes()
    delta = tmp_path / "repair.parquet"
    base.assign(close=11.).to_parquet(delta, index=False)

    def checkpoint():
        if list(tmp_path.glob(".daily-merge-*.parquet")):
            raise CancelledError("cancel before canonical replacement")

    original_replace = Path.replace

    def replace(source, target):
        if Path(target) == path:
            raise OSError("simulated replace failure")
        return original_replace(source, target)

    if failure == "replace":
        monkeypatch.setattr(Path, "replace", replace)
    with pytest.raises(CancelledError if failure == "cancel" else OSError):
        DailyWriter(path).merge_files([delta], checkpoint=checkpoint if failure == "cancel" else lambda: None)
    assert path.read_bytes() == before
    assert not list(tmp_path.glob(".daily-merge-*"))
