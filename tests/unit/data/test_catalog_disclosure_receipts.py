import json

import pandas as pd

from traderharness.data import catalog


def test_complete_empty_disclosure_query_is_distinct_from_missing_collection(tmp_path):
    folder = tmp_path / ".disclosure_coverage"
    folder.mkdir()
    (folder / "empty.json").write_text(
        json.dumps(
            dict(
                version=1,
                dataset="announcements",
                complete=True,
                committed=True,
                source_scope="source_wide",
                start_date="2026-09-24",
                end_date="2026-09-24",
                as_of="2026-09-25T08:00:00+08:00",
            )
        ),
        encoding="utf-8",
    )
    row = catalog.check(tmp_path, ["announcements"], "2026-09-24", "2026-09-24")["checks"][0]
    assert row["collection_complete"] is True
    assert row["ready"] is None
    assert row["rows_in_range"] == 0


def test_disclosure_rows_do_not_certify_pagination_complete(tmp_path):
    pd.DataFrame([dict(display_time="2026-09-24 10:00", id="one")]).to_parquet(tmp_path / "news_cls.parquet")
    row = catalog.check(tmp_path, ["news"], "2026-09-24", "2026-09-24")["checks"][0]
    assert row["rows_in_range"] == 1
    assert row["collection_complete"] is False
    assert row["missing_collection_dates"] == ["2026-09-24"]
