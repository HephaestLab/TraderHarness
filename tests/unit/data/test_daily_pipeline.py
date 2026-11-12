from datetime import date
from threading import Barrier

import pandas as pd
import pytest

from traderharness.data.daily_pipeline import DailyPipeline
from traderharness.data.management import CancelledError, DataManagement

START, END = date(2026, 9, 7), date(2026, 9, 8)


def bars(code, days=(START, END), price=10):
    return pd.DataFrame(
        [
            dict(
                stock_code=code,
                date=pd.Timestamp(day),
                open=price,
                high=price + 1,
                low=price - 1,
                close=price,
                volume=1000.0,
                amount=float(price * 1000),
            )
            for day in days
        ]
    )


def test_daily_volume_unit_mismatch_is_refetched_and_rejected(tmp_path):
    from traderharness.data.daily_pipeline import validate_daily

    bad = bars("000001")
    bad["volume"] /= 100
    bad.to_parquet(tmp_path / "daily.parquet")
    assert DailyPipeline(tmp_path, providers={})._existing(["000001"], START, END) == {}
    with pytest.raises(ValueError, match="量额"):
        validate_daily(bad, "000001", START, END)


def test_whole_market_daily_batch_does_not_build_thousands_of_stock_concats(tmp_path, monkeypatch):
    def per_security_concat(*args):
        raise AssertionError("bulk days must remain columnar until committed")

    monkeypatch.setattr("traderharness.data.daily_pipeline._merge_daily_frames", per_security_concat)

    class Bulk:
        def fetch_day(self, day):
            return pd.concat([bars(f"{code:06}", [day]) for code in range(1, 41)])

    result = DailyPipeline(tmp_path, providers={"bulk": Bulk()}).collect(
        [f"{code:06}" for code in range(1, 41)], START, END, universe_mode="all")
    assert not result.failures
    assert result.rows == 80
    assert len(pd.concat([pd.read_parquet(p) for p in result.paths])) == 80


def test_bulk_daily_failure_uses_independent_bulk_backup_without_per_stock_fanout(tmp_path):
    calls = []

    class Broken:
        def fetch_day(self, day):
            calls.append(("broken", day))
            raise ConnectionError("bulk disconnected")

    class Backup:
        authoritative_day_universe = True

        def fetch_day(self, day):
            calls.append(("backup", day))
            return pd.concat([bars("000001", [day]), bars("600000", [day])])

    pipeline = DailyPipeline(tmp_path, providers={"broken": Broken(), "backup": Backup()})
    result = pipeline.collect(["000001"], START, END, universe_mode="all")
    assert not result.failures and result.rows == 4
    assert [item for item in calls if item[0] == "backup"] == [("backup", START), ("backup", END)]
    assert pipeline.metrics["suppliers"]["broken"]["errors"] == 2
    assert pipeline.metrics["suppliers"]["backup"]["rows"] == 4


def test_bulk_source_priority_avoids_slow_primary_without_changing_small_selection(tmp_path):
    calls = []

    class Slow:
        day_batch_priority = 20

        def fetch_day(self, day):
            calls.append(("slow", day))
            raise AssertionError("healthy lower-latency batch source should be tried first")

    class Fast:
        day_batch_priority = 10
        authoritative_day_universe = True

        def fetch_day(self, day):
            calls.append(("fast", day))
            return bars("000001", [day])

    result = DailyPipeline(tmp_path, providers={"slow": Slow(), "fast": Fast()}).collect(
        ["000001"], START, END, universe_mode="all")
    assert not result.failures
    assert calls == [("fast", START), ("fast", END)]


def test_daily_management_uses_bounded_file_merge_for_short_increment(tmp_path, monkeypatch):
    from traderharness.data.writers import DailyWriter

    bars("000001", [date(2026, 9, 4)]).to_parquet(tmp_path / "daily.parquet")

    class Bulk:
        authoritative_day_universe = True

        def fetch_day(self, day):
            return bars("000001", [day])

    def forbidden(self, delta):
        raise AssertionError("daily incremental commit must not load the whole canonical table in pandas")

    monkeypatch.setattr(DailyWriter, "merge", forbidden)
    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["daily"], str(START), str(END))
    manager.run(job["id"], providers={"daily": DailyPipeline(tmp_path, providers={"bulk": Bulk()})})
    outcome = manager.get(job["id"])
    assert outcome["status"] == "completed", outcome.get("results")
    assert outcome["results"]["daily"]["rows_added"] == 2
    assert len(pd.read_parquet(tmp_path / "daily.parquet")) == 3


def test_bulk_provider_aliases_do_not_create_two_tradable_entities(tmp_path):
    day = date(2022, 9, 5)

    class Provider:
        authoritative_day_universe = True

        def fetch_day(self, requested):
            return pd.concat([bars("300114", [requested]), bars("302132", [requested])])

    result = DailyPipeline(tmp_path, providers={"bulk": Provider()}).collect(
        ["302132"], day, day, universe_mode="all")
    assert result.rows == 1 and not result.failures
    assert set(pd.concat([pd.read_parquet(p) for p in result.paths]).stock_code) == {"302132"}


def test_bulk_membership_is_independent_from_quotes_and_missing_new_member_is_fetched(tmp_path):
    calls = []

    class Archive:
        authoritative_day_universe = True
        bulk_only = True

        def expected_members(self, day):
            return {"000001", "600000"}

        def fetch_day(self, day):
            return bars("000001", [day])

    class Fallback:
        def fetch(self, codes, start, end):
            calls.extend(codes)
            frame = bars(codes[0])
            frame["volume"] = frame["amount"] = 0.0
            frame["tradestatus"] = "0"
            return frame

    result = DailyPipeline(tmp_path, providers={"archive": Archive(), "fallback": Fallback()}).collect(
        ["000001"], START, END, universe_mode="all")
    assert not result.failures and calls == ["600000"]
    frame = pd.concat([pd.read_parquet(p) for p in result.paths])
    assert len(frame) == 4 and set(frame.stock_code) == {"000001", "600000"}
    assert frame.loc[frame.stock_code == "600000", "tradestatus"].eq("0").all()


def test_bulk_quotes_outside_independent_membership_trigger_fallback(tmp_path):
    class Broken:
        authoritative_day_universe = True
        bulk_only = True

        def expected_members(self, day):
            return {"000001"}

        def fetch_day(self, day):
            return pd.concat([bars("000001", [day]), bars("600000", [day])])

    class Backup:
        authoritative_day_universe = True

        def fetch_day(self, day):
            return bars("000001", [day])

    pipeline = DailyPipeline(tmp_path, providers={"broken": Broken(), "backup": Backup()})
    result = pipeline.collect(["000001"], START, END, universe_mode="all")
    assert result.rows == 2 and not result.failures
    assert pipeline.metrics["suppliers"]["broken"]["errors"] == 2


def test_bulk_only_provider_is_never_used_for_per_security_fetch(tmp_path):
    class Bulk:
        bulk_only = True
        supports_day_batch = False

        def fetch(self, *args):
            pytest.fail("bulk-only provider must not enter regular scheduler")

    class Normal:
        def fetch(self, codes, start, end):
            return bars(codes[0])

    result = DailyPipeline(tmp_path, providers={"bulk": Bulk(), "normal": Normal()}).collect(
        ["000001"], START, END)
    assert result.rows == 2 and not result.failures


def test_small_selected_history_does_not_download_whole_market_archive(tmp_path):
    class Bulk:
        def prepare_interval(self, *args, **kwargs):
            pytest.fail("one security should use its bounded range endpoint")

    pipeline = DailyPipeline(tmp_path, providers={"bulk": Bulk()})
    result = pipeline.prefill_existing(["000001"], date(2022, 1, 1), END)
    assert result.paths == []


def test_daily_failure_preserves_other_codes_and_retry_fetches_only_holes(tmp_path):
    calls = []

    class Provider:
        def fetch(self, codes, start, end):
            calls.extend(codes)
            if codes == ["000002"]:
                raise ConnectionError("upstream down")
            return bars(codes[0])

    manager = DataManagement(tmp_path, launch=False)
    job = manager.create(["daily"], str(START), str(END), codes=["000001", "000002"])
    manager.run(job["id"], providers={"daily": DailyPipeline(tmp_path, providers={"fast": Provider()})})
    done = manager.get(job["id"])
    assert done["status"] == "partial"
    assert done["results"]["daily"]["failed_shards"] == 1
    assert done["results"]["daily"]["check"]["ready"] is False
    assert set(pd.read_parquet(tmp_path / "daily.parquet").stock_code) == {"000001"}
    # One stock per day must not make a partial whole-market download look ready.
    assert manager.check(["daily"], str(START), str(END))["checks"][0]["ready"] is False
    from traderharness.data.preflight import session_check

    assert session_check(tmp_path, "daily", [START, END])["ready"] is False

    class Recovered:
        def fetch(self, codes, start, end):
            assert codes == ["000002"]
            return bars(codes[0])

    retry = manager.retry(job["id"])
    manager.run(retry["id"], providers={"daily": DailyPipeline(tmp_path, providers={"fast": Recovered()})})
    assert manager.get(retry["id"])["status"] == "completed"
    assert len(pd.read_parquet(tmp_path / "daily.parquet")) == 4
    assert manager.check(["daily"], str(START), str(END))["checks"][0]["ready"] is True


def test_daily_small_batch_keeps_successes_when_one_security_fails(tmp_path):
    class Batch:
        batch_size = 5

        def fetch_many(self, codes, start, end):
            assert codes == ["000001", "000002"]
            return bars("000001"), ["000002"]

    result = DailyPipeline(tmp_path, providers={"batch": Batch()}).collect(["000001", "000002"], START, END)
    assert result.rows == 2 and len(result.paths) == 1
    assert result.failures[0]["code"] == "000002"


def test_one_failed_connection_is_not_counted_as_five_independent_outages(tmp_path):
    class Batch:
        batch_size = 5
        calls = 0

        def fetch_many(self, codes, start, end):
            self.calls += 1
            if self.calls == 1:
                return pd.DataFrame(), codes
            return pd.concat([bars(code) for code in codes]), []

    provider = Batch()
    result = DailyPipeline(tmp_path, providers={"batch": provider}).collect(
        [f"{i:06}" for i in range(1, 11)], START, END
    )
    assert provider.calls == 2
    assert len(result.paths) == 5 and len(result.failures) == 5


def test_cli_updater_uses_daily_shards_and_preserves_partial_data(tmp_path):
    from traderharness.data.updater import DataUpdater

    class Partial:
        def fetch(self, codes, start, end):
            if codes == ["000002"]:
                raise ConnectionError("down")
            return bars("000001")

    pd.concat([bars("000001", [date(2026, 9, 4)]), bars("000002", [date(2026, 9, 4)])]).to_parquet(
        tmp_path / "daily.parquet"
    )
    updater = DataUpdater(tmp_path, daily_provider=DailyPipeline(tmp_path, providers={"one": Partial()}))
    with pytest.raises(RuntimeError, match="日线"):
        updater.update(only={"daily"}, since=START, end=END)
    assert len(pd.read_parquet(tmp_path / "daily.parquet")) == 4
    assert DataManagement(tmp_path).check(["daily"], str(START), str(END))["checks"][0]["ready"] is False
    assert updater._next_date("daily") == START


def test_catchup_plan_does_not_skip_known_older_daily_gaps(tmp_path):
    from traderharness.data.daily_gaps import record_missing

    pd.concat([bars("000001"), bars("000002", [END])]).to_parquet(tmp_path / "daily.parquet")
    record_missing(tmp_path, {"000002": {START}}, {})
    manager = DataManagement(tmp_path)
    assert manager.plan_latest(["daily"])["ranges"]["daily"]["start_date"] == str(START)
    assert manager.plan_latest(["daily"], ["000001"])["ranges"]["daily"]["start_date"] == str(END)


def test_daily_independent_suppliers_overlap_and_fallback_without_batch_retry(tmp_path):
    barrier = Barrier(2, timeout=4)
    calls = []

    class Bad:
        def fetch(self, codes, start, end):
            barrier.wait()
            raise ConnectionError("connection down")

    class Good:
        def fetch(self, codes, start, end):
            calls.extend(codes)
            if len(calls) == 1:
                barrier.wait()
            return bars(codes[0])

    result = DailyPipeline(tmp_path, providers={"bad": Bad(), "good": Good()}).collect(["000001", "000002"], START, END)
    assert result.failures == []
    assert sorted(calls) == ["000001", "000002"]
    assert result.rows == 4


def test_daily_durable_cache_survives_cancel_before_canonical_merge(tmp_path):
    cancel = False

    class Provider:
        def fetch(self, codes, start, end):
            return bars(codes[0])

    def progress(**values):
        nonlocal cancel
        cancel |= values.get("saved_shards", 0) == 1

    def checkpoint():
        if cancel:
            raise CancelledError()

    pipeline = DailyPipeline(tmp_path, providers={"fast": Provider()})
    with pytest.raises(CancelledError):
        pipeline.collect(["000001", "000002"], START, END, checkpoint=checkpoint, progress=progress)

    class Remaining:
        def fetch(self, codes, start, end):
            assert codes == ["000002"]
            return bars(codes[0])

    result = DailyPipeline(tmp_path, providers={"fast": Remaining()}).collect(["000001", "000002"], START, END)
    assert result.reused == 1 and result.rows == 4 and result.failures == []


def test_daily_canonical_internal_gap_is_requested_without_refetching_covered_days(tmp_path):
    bars("000001", [START]).to_parquet(tmp_path / "daily.parquet")

    class Provider:
        def fetch(self, codes, start, end):
            assert start == end == END
            return bars("000001", [END])

    result = DailyPipeline(tmp_path, providers={"fast": Provider()}).collect(["000001"], START, END)
    assert result.rows == 1 and not result.failures


@pytest.mark.parametrize("problem", ["wrong_code", "bad_ohlc", "nonfinite", "empty", "conflicting_duplicate"])
def test_daily_invalid_payload_never_enters_cache(tmp_path, problem):
    class Provider:
        def fetch(self, codes, start, end):
            frame = bars("000001")
            if problem == "wrong_code":
                frame["stock_code"] = "600000"
            elif problem == "bad_ohlc":
                frame["high"] = 5
            elif problem == "nonfinite":
                frame["amount"] = float("inf")
            elif problem == "empty":
                frame = frame.iloc[:0]
            else:
                frame = pd.concat([frame, frame.assign(close=10.5)])
            return frame

    result = DailyPipeline(tmp_path, providers={"bad": Provider()}).collect(["000001"], START, END)
    assert len(result.failures) == 1
    assert not result.paths


def test_daily_partial_range_saves_valid_days_without_claiming_complete(tmp_path):
    class Provider:
        def fetch(self, *args):
            return bars("000001", [START])

    result = DailyPipeline(tmp_path, providers={"short": Provider()}).collect(["000001"], START, END)
    assert result.rows == 1 and len(result.paths) == 1
    assert len(result.failures) == 1


def test_daily_all_sources_down_stops_bounded_and_reports_remaining(tmp_path):
    calls = []

    class Down:
        def fetch(self, codes, *args):
            calls.extend(codes)
            raise ConnectionError("offline")

    codes = [f"{n:06}" for n in range(1, 101)]
    result = DailyPipeline(tmp_path, providers={"down": Down()}).collect(codes, START, END)
    assert len(calls) == 2
    assert len(result.failures) == 100


def test_minute_historical_range_does_not_wait_for_unrelated_daily_failure(tmp_path, monkeypatch):
    bars("000001").to_parquet(tmp_path / "daily.parquet")
    manager = DataManagement(tmp_path, launch=False)
    entered = []

    def update(updater, name, job, *args, **kwargs):
        entered.append(name)
        if name == "daily":
            raise ConnectionError("newer dates unavailable")
        return {"status": "completed"}

    monkeypatch.setattr(manager, "_update_one", update)
    job = manager.create(
        ["daily", "5min"],
        str(START),
        "2026-09-09",
        codes=["000001"],
        ranges={
            "daily": {"start_date": "2026-09-09", "end_date": "2026-09-09"},
            "5min": {"start_date": str(START), "end_date": str(END)},
        },
    )
    manager.run(job["id"], providers={})
    assert "5min" in entered
    assert manager.get(job["id"])["results"]["5min"]["status"] == "completed"


def test_many_daily_codes_use_one_whole_market_request_per_day(tmp_path):
    codes = [f"{i:06}" for i in range(1, 41)]
    calls = []

    class Bulk:
        def fetch_day(self, day):
            calls.append(day)
            return pd.concat([bars(code, [day]) for code in codes])

        def fetch(self, *args):
            pytest.fail("bulk-capable short all-market gaps must not request each stock")

    result = DailyPipeline(tmp_path, providers={"bulk": Bulk()}).collect(codes, START, END)
    assert calls == [START, END]
    assert result.rows == 80 and not result.failures
    assert len(result.paths) == 2  # One day file, not forty per-security writes.


def test_small_daily_selection_uses_long_range_query(tmp_path):
    class Bulk:
        def fetch_day(self, day):
            pytest.fail("one stock must not download the whole market")

        def fetch(self, codes, start, end):
            return bars(codes[0])

    result = DailyPipeline(tmp_path, providers={"bulk": Bulk()}).collect(["000001"], START, END)
    assert result.rows == 2 and not result.failures


def test_whole_market_mode_discovers_new_stock_even_if_seed_data_complete(tmp_path):
    bars("000001").to_parquet(tmp_path / "daily.parquet")

    class Bulk:
        def fetch_day(self, day):
            frames = [bars("000001", [day])]
            if day == END:
                frames.append(bars("001999", [day]))
            return pd.concat(frames)

    result = DailyPipeline(tmp_path, providers={"bulk": Bulk()}).collect(["000001"], START, END, universe_mode="all")
    frame = pd.concat([pd.read_parquet(path) for path in result.paths])
    assert set(frame.stock_code) == {"001999"}
    assert list(frame.date.dt.date) == [END]
    assert not result.failures
    from traderharness.data.daily_gaps import known_daily_gaps
    from traderharness.data.writers import DailyWriter

    DailyWriter(tmp_path / "daily.parquet").merge(frame)
    pipeline = DailyPipeline(tmp_path, providers={"bulk": Bulk()})
    pipeline.confirm_committed(["000001"], START, END)
    assert known_daily_gaps(tmp_path, START, END)["missing_stock_days"] == 0
    again = pipeline.collect(["000001"], START, END, universe_mode="all")
    assert again.rows == 0 and not again.failures


def test_daily_existing_nonfinite_amount_is_refetched(tmp_path):
    bars("000001").assign(amount=float("nan")).to_parquet(tmp_path / "daily.parquet")

    class Good:
        def fetch(self, codes, start, end):
            return bars(codes[0])

    result = DailyPipeline(tmp_path, providers={"good": Good()}).collect(["000001"], START, END)
    assert result.rows == 2


def test_range_response_cannot_overwrite_existing_day_between_holes(tmp_path):
    middle, last = END, date(2026, 9, 9)
    bars("000001", [middle], price=99).to_parquet(tmp_path / "daily.parquet")

    class Good:
        def fetch(self, codes, start, end):
            return bars(codes[0], [START, middle, last], price=10)

    result = DailyPipeline(tmp_path, providers={"good": Good()}).collect(["000001"], START, last)
    assert result.rows == 2 and not result.failures
    assert set(pd.read_parquet(result.paths[0]).date.dt.date) == {START, last}


def test_bulk_partial_security_falls_back_without_repeating_batch_query(tmp_path):
    codes = [f"{i:06}" for i in range(1, 41)]
    calls = []

    class Bulk:
        def fetch_day(self, day):
            calls.append(("bulk", day))
            return pd.concat([bars(code, [day]) for code in codes[:-1]])

        def fetch(self, *args):
            pytest.fail("Do not refetch missing bulk securities on the same source")

    class Backup:
        def fetch(self, codes, start, end):
            assert codes == ["000040"]
            calls.append(("backup", codes[0]))
            return bars(codes[0])

    result = DailyPipeline(tmp_path, providers={"bulk": Bulk(), "backup": Backup()}).collect(codes, START, END)
    assert calls == [("bulk", START), ("bulk", END), ("backup", "000040")]
    assert result.rows == 80 and not result.failures


def test_old_sdk_selected_can_fallback_but_whole_market_discovery_stays_partial(tmp_path):
    class Old:
        supports_day_batch = False

        def fetch_day(self, day):
            pytest.fail("Capability detection must prevent calling missing SDK API")

        def fetch(self, codes, start, end):
            return bars(codes[0])

    pipeline = DailyPipeline(tmp_path, providers={"old": Old()})
    result = pipeline.collect(["000001"], START, END, universe_mode="all")
    assert result.rows == 2
    assert result.failures[0]["code"] == "__universe__"
    assert "0.9.4" in result.failures[0]["error"]


def test_batch_cache_resume_after_cancel_reuses_successful_day(tmp_path, monkeypatch):
    from traderharness.data import daily_sources as sources

    codes = [f"{i:06}" for i in range(1, 41)]
    calls = []
    cancelled = False
    monkeypatch.setattr(sources, "_batch_capability", lambda: (True, None))

    def request(self, mode, codes_arg, start, end):
        assert mode == "day"
        calls.append(start)
        return {
            "responses": [
                {
                    "fields": sources.DAILY_FIELDS.split(","),
                    "rows": [
                        [str(start), "sz." + code, "10", "11", "9", "10", "1000", "10000", "1", "3"] for code in codes
                    ],
                }
            ],
            "failed": [],
        }

    monkeypatch.setattr(sources.BaostockDailySource, "_request", request)
    monkeypatch.setattr(sources.BaostockDailySource, "metrics", property(lambda self: {}))

    def progress(**values):
        nonlocal cancelled
        cancelled = values.get("batch_days") == 1

    def checkpoint():
        if cancelled:
            raise CancelledError()

    pipeline = DailyPipeline(tmp_path, providers={"bao": sources.BaostockDailySource(tmp_path)})
    with pytest.raises(CancelledError):
        pipeline.collect(codes, START, END, checkpoint=checkpoint, progress=progress)
    result = DailyPipeline(tmp_path, providers={"bao": sources.BaostockDailySource(tmp_path)}).collect(
        codes, START, END
    )
    assert calls == [START, END]
    assert result.rows == 80 and not result.failures


def test_daily_rejects_unclosed_session_before_any_provider_request(tmp_path, monkeypatch):
    monkeypatch.setattr("traderharness.data.catalog.latest_session", lambda: START)

    class Provider:
        def fetch_day(self, day):
            pytest.fail("Unclosed trading day must not trigger a request")

    with pytest.raises(ValueError, match="尚未收盘"):
        DailyPipeline(tmp_path, providers={"bulk": Provider()}).collect([], START, END, universe_mode="all")


def test_whole_market_snapshot_does_not_request_every_retired_or_future_registry_code(tmp_path):
    from traderharness.data.daily_gaps import known_daily_gaps

    class Complete:
        authoritative_day_universe = True

        def fetch_day(self, day):
            return bars("000001", [day])

        def fetch(self, *args):
            pytest.fail("No fallback for static-registry codes outside a complete day's universe")

    updates = []
    result = DailyPipeline(tmp_path, providers={"bao": Complete()}).collect(
        ["000001", "000002", "302132"], START, END, universe_mode="all", progress=lambda **row: updates.append(row)
    )
    assert result.rows == 2 and not result.failures
    gaps = known_daily_gaps(tmp_path, START, END)
    assert {x["stock_code"] for x in gaps["missing_examples"]} == {"000001"}
    assert (tmp_path / ".daily_shards/universes" / f"{START}.json").is_file()
    assert updates[-1]["saved_shards"] == 1
    assert updates[-1]["resolved_without_rows"] == 2
    assert updates[-1]["completed_units"] == updates[-1]["total_shards"] == 3


def test_snapshot_omitting_locally_known_active_security_is_not_authoritative(tmp_path):
    pd.concat([bars("000002", [date(2026, 9, 4)]), bars("000002", [date(2026, 9, 9)])]).to_parquet(
        tmp_path / "daily.parquet"
    )

    class Truncated:
        authoritative_day_universe = True

        def fetch_day(self, day):
            return bars("000001", [day])

        def fetch(self, *args):
            pytest.fail("Broken whole-market response must not become a retry storm")

    result = DailyPipeline(tmp_path, providers={"bao": Truncated()}).collect(
        ["000001", "000002"], START, END, universe_mode="all"
    )
    assert result.failures and any("已知活动" in row["error"] for row in result.failures)
    assert not result.paths


def test_incomplete_bulk_universe_tries_next_bulk_source_before_abandoning_day(tmp_path):
    pd.concat([bars("000002", [date(2026, 9, 4)]), bars("000002", [date(2026, 9, 9)])]).to_parquet(
        tmp_path / "daily.parquet"
    )
    calls = []

    class Truncated:
        authoritative_day_universe = True

        def fetch_day(self, day):
            return bars("000001", [day])

        def fetch(self, *args):
            pytest.fail("An incomplete universe must not trigger per-stock retries")

    class Complete(Truncated):
        def fetch_day(self, day):
            calls.append(day)
            return pd.concat([bars("000001", [day]), bars("000002", [day])])

    pipeline = DailyPipeline(tmp_path, providers={"truncated": Truncated(), "complete": Complete()})
    result = pipeline.collect(["000001", "000002"], START, END, universe_mode="all")
    assert calls == [START, END]
    assert result.rows == 4 and not result.failures
    assert pipeline.metrics["suppliers"]["truncated"]["errors"] == 2


def test_new_bulk_dates_do_not_run_per_security_dataframe_joins(tmp_path, monkeypatch):
    codes = [f"{number:06}" for number in range(1, 41)]
    joins = []
    original = pd.DataFrame.merge

    def track(self, *args, **kwargs):
        joins.append(True)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pd.DataFrame, "merge", track)

    class Bulk:
        def fetch_day(self, day):
            return pd.concat([bars(code, [day]) for code in codes])

    result = DailyPipeline(tmp_path, providers={"bulk": Bulk()}).collect(codes, START, END)
    assert result.rows == 80 and len(result.paths) == 2 and not result.failures
    assert joins == []


def test_overlapping_daily_append_still_rejects_different_source_prices():
    from traderharness.data.daily_pipeline import _merge_daily_frames

    earlier = bars("000001", [START])
    conflicting = bars("000001", [START, END], price=20)
    with pytest.raises(ValueError, match="冲突"):
        _merge_daily_frames(earlier, conflicting)
    assert earlier.iloc[0].close == 10 and len(earlier) == 1


def test_overlapping_daily_append_preserves_prior_tolerated_observation():
    from traderharness.data.daily_pipeline import _merge_daily_frames

    earlier = bars("000001", [START])
    incoming = bars("000001", [START, END]).assign(volume=1001.0, amount=10000.5)
    result = _merge_daily_frames(earlier, incoming)
    assert list(result.date.dt.date) == [START, END]
    assert list(result.volume) == [1000, 1001]


def test_failed_whole_market_day_does_not_expand_into_per_security_fallback(tmp_path):
    from traderharness.data.daily_gaps import known_daily_gaps

    codes = ["000001", "000002"]
    backup_calls = []

    class Bulk:
        def fetch_day(self, day):
            if day == START:
                raise ConnectionError("bulk retries exhausted")
            return pd.concat([bars(code, [day]) for code in codes])

    class Backup:
        def fetch(self, codes, start, end):
            backup_calls.append((codes, start, end))
            return bars(codes[0], [START])

    result = DailyPipeline(tmp_path, providers={"bulk": Bulk(), "backup": Backup()}).collect(
        codes, START, END, universe_mode="all"
    )
    assert backup_calls == []
    assert result.rows == 2
    assert any(row["code"] == "__universe__" and row["start"] == str(START) for row in result.failures)
    assert {row["code"] for row in result.failures} == {*codes, "__universe__"}
    assert known_daily_gaps(tmp_path, START, END)["missing_stock_days"] == 4


def test_failed_bulk_day_in_selected_mode_still_uses_per_security_backup(tmp_path):
    codes = [f"{number:06}" for number in range(1, 41)]
    backup_calls = []

    class Bulk:
        def fetch_day(self, day):
            if day == START:
                raise ConnectionError("bulk retries exhausted")
            return pd.concat([bars(code, [day]) for code in codes])

    class Backup:
        def fetch(self, codes, start, end):
            assert start == end == START
            backup_calls.extend(codes)
            return bars(codes[0], [START])

    result = DailyPipeline(tmp_path, providers={"bulk": Bulk(), "backup": Backup()}).collect(codes, START, END)
    assert backup_calls == codes
    assert result.rows == 80 and not result.failures


def test_all_mode_can_repair_individual_errors_outside_failed_bulk_day(tmp_path):
    calls = []

    class Bulk:
        def fetch_day(self, day):
            if day == START:
                raise ConnectionError("bulk retries exhausted")
            return pd.concat([bars("000001", [day]), bars("000002", [day]).assign(high=1)])

    class Backup:
        def fetch(self, codes, start, end):
            calls.append((codes, start, end))
            return bars(codes[0], [start])

    result = DailyPipeline(tmp_path, providers={"bulk": Bulk(), "backup": Backup()}).collect(
        ["000001", "000002"], START, END, universe_mode="all"
    )
    assert calls == [(["000002"], END, END)]
    assert result.rows == 2
    assert all(row["start"] == row["end"] == str(START) for row in result.failures)


@pytest.mark.parametrize("cache_mode", ["complete", "mixed"])
def test_all_mode_cache_resume_keeps_seed_shard_identity_and_all_staged_dates(tmp_path, cache_mode):
    from traderharness.data.daily_gaps import known_daily_gaps
    from traderharness.data.writers import DailyWriter

    codes = ["000001", "000002"]

    class Initial:
        def fetch(self, codes, start, end):
            days = [START] if cache_mode == "mixed" and codes == ["000002"] else [START, END]
            return bars(codes[0], days)

    DailyPipeline(tmp_path, providers={"initial": Initial()}).collect(codes, START, END)
    assert not (tmp_path / "daily.parquet").exists()

    class Bulk:
        def fetch_day(self, day):
            frames = [bars(code, [day]) for code in codes]
            if day == END:
                frames.append(bars("001999", [day]))
            return pd.concat(frames)

    pipeline = DailyPipeline(tmp_path, providers={"bulk": Bulk()})
    result = pipeline.collect(codes, START, END, universe_mode="all")
    assert result.reused == 2
    assert pipeline.metrics["discovered_codes"] == 1
    assert pipeline.metrics["total_shards"] == pipeline.metrics["saved_shards"] == 3
    assert result.rows == 5 and not result.failures
    output = pd.concat([pd.read_parquet(path) for path in result.paths]).reset_index(drop=True)
    expected = pd.concat([bars(code) for code in codes] + [bars("001999", [END])]).reset_index(drop=True)
    expected["date"] = expected.date.dt.as_unit("ms")
    pd.testing.assert_frame_equal(
        output.sort_values(["stock_code", "date"]).reset_index(drop=True),
        expected.sort_values(["stock_code", "date"]).reset_index(drop=True),
    )
    # Staging cannot pretend that the canonical writer has already committed.
    assert known_daily_gaps(tmp_path, START, END)["missing_stock_days"] == 5
    assert not (tmp_path / "daily.parquet").exists()
    DailyWriter(tmp_path / "daily.parquet").merge(output)
    pipeline.confirm_committed(codes, START, END)
    assert known_daily_gaps(tmp_path, START, END)["missing_stock_days"] == 0


def test_all_mode_bulk_cooldown_does_not_spill_remaining_days_into_backup(tmp_path):
    days = [START, END, date(2026, 9, 9)]
    bulk_calls, backup_calls = [], []

    class Down:
        def fetch_day(self, day):
            bulk_calls.append(day)
            raise ConnectionError("offline")

    class Backup:
        def fetch(self, codes, start, end):
            backup_calls.append(codes)
            return bars(codes[0], days)

    result = DailyPipeline(tmp_path, providers={"bulk": Down(), "backup": Backup()}).collect(
        ["000001"], days[0], days[-1], universe_mode="all"
    )
    assert bulk_calls == days[:2]
    assert backup_calls == []
    assert not result.paths
    assert len([row for row in result.failures if row["code"] == "__universe__"]) == 3


def test_all_mode_backup_range_filters_blocked_internal_day(tmp_path):
    days = [START, END, date(2026, 9, 9)]
    calls = []

    class Bulk:
        def fetch_day(self, day):
            if day == END:
                raise ConnectionError("offline")
            return pd.concat([bars("000001", [day]), bars("000002", [day]).assign(high=1)])

    class Backup:
        def fetch(self, codes, start, end):
            calls.append((codes, start, end))
            return bars(codes[0], days)

    result = DailyPipeline(tmp_path, providers={"bulk": Bulk(), "backup": Backup()}).collect(
        ["000001", "000002"], days[0], days[-1], universe_mode="all"
    )
    assert calls == [(["000002"], days[0], days[-1])]
    output = pd.concat([pd.read_parquet(path) for path in result.paths])
    assert len(output) == result.rows == 4
    assert set(output.date.dt.date) == {days[0], days[-1]}
    assert all(row["start"] == row["end"] == str(END) for row in result.failures)
