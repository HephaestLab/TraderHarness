from datetime import date, datetime

import pandas as pd
import pytest

from traderharness.data.news_data_manager import NewsDataManager


def loaded(tmp_path):
    frame = pd.DataFrame(
        [
            dict(stock_code="601012", title="legacy date", announcement_time=pd.Timestamp("2026-03-05")),
            dict(
                stock_code="601012",
                title="exact midnight",
                announcement_time=pd.Timestamp("2026-03-05"),
                time_precision="timestamp",
            ),
            dict(
                stock_code="601012",
                title="new date",
                announcement_time=pd.Timestamp("2026-03-05"),
                time_precision="date",
                available_at=pd.Timestamp("2026-03-06"),
                raw_announcement_time=pd.Timestamp("2026-03-05"),
            ),
            dict(
                stock_code="601012",
                title="later index",
                announcement_time=pd.Timestamp("2026-03-04 17:00"),
                time_precision="timestamp",
                available_at=pd.Timestamp("2026-03-05 14:00"),
            ),
        ]
    )
    path = tmp_path / "announcements.parquet"
    frame.to_parquet(path, index=False)
    original = path.read_bytes()
    manager = NewsDataManager(dataset_dir=tmp_path)
    manager.load()
    assert path.read_bytes() == original
    return manager


def test_p0_and_intraday_use_available_time_and_legacy_precision(tmp_path):
    manager = loaded(tmp_path)
    premarket = manager.get_p0_announcements({"601012"}, datetime(2026, 3, 4, 15), datetime(2026, 3, 5, 9, 30))
    assert [x["title"] for x in premarket] == ["exact midnight"]
    today, _ = manager.get_window_news({"601012"}, datetime(2026, 3, 5, 9), datetime(2026, 3, 5, 15))
    assert [x["title"] for x in today] == ["later index"]
    tomorrow = manager.get_p0_announcements({"601012"}, datetime(2026, 3, 5, 15), datetime(2026, 3, 6, 9, 30))
    assert {x["title"] for x in tomorrow} == {"legacy date", "new date"}
    legacy = manager.announcements.iloc[0]
    assert legacy.legacy_date_precision
    assert legacy.raw_announcement_time == pd.Timestamp("2026-03-05")
    assert manager.announcements.attrs["visibility_policy"] == "announcement_available_at_v1"


@pytest.mark.asyncio
@pytest.mark.parametrize("live", [False, True])
async def test_all_announcement_tools_exclude_date_only_until_next_day(tmp_path, live):
    from tests.unit.tools.test_news_evidence import _ctx
    from traderharness.agents.sandbox.api import NewsAPI
    from traderharness.tools.news import handle_get_announcement_evidence, handle_get_announcements

    ctx = _ctx()
    ctx.tool_call_cache["_announcements_data"] = loaded(tmp_path).announcements
    if live:
        ctx.tool_call_cache["_market_as_of"] = datetime(2026, 3, 5, 10)
    for handler in [handle_get_announcement_evidence, handle_get_announcements]:
        result = await handler({"stock_code": "601012"}, ctx)
        assert [x["title"] for x in result["announcements"]] == ["exact midnight"]
    assert [x["title"] for x in NewsAPI(ctx).get_announcements("601012")] == ["exact midnight"]
    ctx.current_date = date(2026, 3, 6)
    if live:
        ctx.tool_call_cache["_market_as_of"] = datetime(2026, 3, 6, 9)
    result = await handle_get_announcements({"stock_code": "601012"}, ctx)
    assert len(result["announcements"]) == 4
