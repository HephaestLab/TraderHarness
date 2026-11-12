from datetime import date

import pandas as pd

from traderharness.data.management import DataManagement


def test_first_financial_batch_is_committed_when_later_batch_fails(tmp_path):
    codes = [f"{i:06d}" for i in range(1, 27)]

    class Provider:
        def fetch(self, selected, start, end):
            if selected == codes[25:]:
                raise RuntimeError("quota exhausted after completed batch")
            return pd.DataFrame([dict(stock_code=c, pub_date=date(2026, 9, 8),
                                      stat_date=date(2026, 6, 30), roe=1.0) for c in selected])

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["fundamentals"], "2026-09-08", "2026-09-08", codes)
    manager.run(job["id"], providers={"fundamentals": Provider()})
    done = manager.get(job["id"])
    assert (tmp_path / "fundamentals.parquet").exists()
    assert len(pd.read_parquet(tmp_path / "fundamentals.parquet")) == 25
    assert done["status"] == "partial"
    assert done["results"]["fundamentals"]["rows_added"] == 25
    assert "quota" in done["results"]["fundamentals"]["error"]
