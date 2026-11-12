"""Date-bounded preload must retain the final day's usable news."""

from datetime import date, datetime

import pandas as pd
import pytest

from traderharness.data.news_data_manager import NewsDataManager


@pytest.mark.parametrize("start", [date(2024, 1, 4), date(2024, 1, 5)])
def test_news_preload_includes_final_day_without_exposing_future_events(tmp_path, start):
    times = pd.to_datetime([
        "2024-01-05 09:00:00", "2024-01-05 10:00:00",
        "2024-01-05 23:59:59.999999", "2024-01-06 00:00:00",
    ], format="mixed")
    pd.DataFrame({
        "id": [1, 2, 3, 4],
        "display_time": times,
        "content": ["央行盘前消息", "央行盘中消息", "央行夜间消息", "央行次日消息"],
        "level": ["A"] * 4,
    }).to_parquet(tmp_path / "news_cls.parquet", index=False)

    manager = NewsDataManager(tmp_path)
    manager.load(start, date(2024, 1, 5))

    assert manager.news["id"].tolist() == [1, 2, 3]
    before_open = manager.get_p1_policy_news(datetime(2024, 1, 4, 15), datetime(2024, 1, 5, 9, 30))
    assert [row["content"] for row in before_open] == ["央行盘前消息"]
    _, intraday = manager.get_window_news(set(), datetime(2024, 1, 5, 9, 30), datetime(2024, 1, 5, 10, 30))
    assert [row["content"] for row in intraday] == ["央行盘中消息"]
