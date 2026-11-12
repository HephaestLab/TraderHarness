import pandas as pd

from traderharness.data.management import DataManagement


def test_retry_reuses_completed_batches_but_new_job_fetches_fresh(tmp_path):
    codes = [f"{i:06d}" for i in range(1, 27)]
    pd.DataFrame(
        dict(stock_code=codes, date=["2026-09-08"] * len(codes), open=10.0, high=10.0, low=10.0, close=10.0, volume=100)
    ).to_parquet(tmp_path / "daily.parquet")
    calls = []

    class Provider:
        failing = True

        def fetch(self, selected, start, end):
            calls.append(list(selected))
            if self.failing and "000026" in selected:
                raise RuntimeError("last batch unavailable")
            return pd.DataFrame(dict(stock_code=selected, date=["2026-09-08"] * len(selected), pe_ttm=10.0))

    provider = Provider()
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["valuation"], "2026-09-08", "2026-09-08", codes=codes)
    manager.run(job["id"], providers={"valuation": provider})
    assert manager.get(job["id"])["status"] == "failed"
    assert list(map(len, calls)) == [25, 1]
    provider.failing = False
    retry = manager.retry(job["id"])
    manager.run(retry["id"], providers={"valuation": provider})
    assert manager.get(retry["id"])["status"] == "completed", manager.get(retry["id"])
    assert list(map(len, calls)) == [25, 1, 1]
    assert len(pd.read_parquet(tmp_path / "valuation.parquet")) == 26
    fresh = manager.create(["valuation"], "2026-09-08", "2026-09-08", codes=codes)
    manager.run(fresh["id"], providers={"valuation": provider})
    assert list(map(len, calls)) == [25, 1, 1, 25, 1]


def test_bad_batch_cannot_poison_resume_cache(tmp_path):
    pd.DataFrame(
        dict(stock_code=["000001"], date=["2026-09-08"], open=10.0, high=10.0, low=10.0, close=10.0, volume=100)
    ).to_parquet(tmp_path / "daily.parquet")

    class Provider:
        calls = 0

        def fetch(self, codes, start, end):
            self.calls += 1
            return pd.DataFrame(
                dict(stock_code=["000002" if self.calls == 1 else "000001"], date=["2026-09-08"], pe_ttm=10.0)
            )

    provider = Provider()
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["valuation"], "2026-09-08", "2026-09-08", codes=["000001"])
    manager.run(job["id"], providers={"valuation": provider})
    assert manager.get(job["id"])["status"] == "failed"
    retry = manager.retry(job["id"])
    manager.run(retry["id"], providers={"valuation": provider})
    assert manager.get(retry["id"])["status"] == "completed", manager.get(retry["id"])
    assert provider.calls == 2
