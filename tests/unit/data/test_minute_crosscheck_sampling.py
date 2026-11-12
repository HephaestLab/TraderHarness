import pandas as pd
import pytest

from traderharness.data.minute_pipeline import MinutePipeline

CODE = "000001"
DAYS = list(pd.bdate_range("2026-10-09", periods=8).date)


def fixtures():
    frames, anchors = [], []
    for day in DAYS:
        times = pd.date_range(f"{day} 09:35", periods=24, freq="5min").append(
            pd.date_range(f"{day} 13:05", periods=24, freq="5min"))
        frames.append(pd.DataFrame(dict(stock_code=CODE, datetime=times, open=10., high=10.2,
                                        low=9.8, close=10., volume=100., amount=1000.)))
        anchors.append(dict(stock_code=CODE, date=day, open=10., high=10.2, low=9.8, close=10.,
                            volume=4800., amount=48000.))
    return pd.concat(frames, ignore_index=True), pd.DataFrame(anchors)


class Source:
    def __init__(self, frame, *, primary=False):
        self.frame, self.canonical_primary = frame, primary
        self.quality_source = "sina" if primary else "baostock"
        self.calls = []

    def fetch(self, codes, start, end):
        self.calls.append((start, end))
        return self.frame[pd.to_datetime(self.frame.datetime).dt.date.between(start, end)].copy()


@pytest.mark.parametrize("cached_days", [0, 2])
def test_conflicting_nth_fresh_candidate_does_not_sample_every_following_candidate(tmp_path, cached_days):
    frame, anchors = fixtures()
    if cached_days:
        seed = Source(frame, primary=True)
        MinutePipeline(tmp_path, providers={"primary": seed}, crosscheck_every=0).collect(
            [CODE], DAYS[0], DAYS[cached_days-1], daily=anchors)
    alternate = frame.copy()
    alternate.loc[alternate.index % 48 == 30, "open"] = 10.05
    primary, backup = Source(frame, primary=True), Source(alternate)
    pipeline = MinutePipeline(tmp_path, providers={"primary": primary, "backup": backup}, crosscheck_every=3)
    result = pipeline.collect([CODE], DAYS[0], DAYS[-1], daily=anchors)
    selected = DAYS[cached_days+2::3]
    assert backup.calls == [(day, day) for day in selected]
    assert [row["start"] for row in result.failures] == [str(day) for day in selected]
    assert all(row["status"] == "source_conflict" and row["evidence"]["kind"] == "source_comparison"
               for row in result.failures)
    assert len(result.paths) == len(DAYS)-len(selected)
    assert result.reused == cached_days
    assert pipeline.metrics["crosscheck_candidates"] == len(DAYS)-cached_days
    assert pipeline.metrics["crosscheck_attempts"] == pipeline.metrics["crosscheck_conflicts"] == len(selected)
    assert pipeline.metrics["crosschecked_shards"] == 0


def test_invalid_primary_attempt_does_not_consume_sampling_slot_before_valid_fallback(tmp_path):
    frame, anchors = fixtures()
    broken = frame.copy()
    broken.loc[0, "amount"] = 100000.
    primary, backup = Source(broken, primary=True), Source(frame)
    pipeline = MinutePipeline(tmp_path, providers={"primary": primary, "backup": backup}, crosscheck_every=3)
    result = pipeline.collect([CODE], DAYS[0], DAYS[-1], daily=anchors)
    # Seven primary candidates followed by the one valid fallback candidate.
    # The invalid primary observation and comparison responses are not candidates.
    assert backup.calls == [(DAYS[3], DAYS[3]), (DAYS[6], DAYS[6]), (DAYS[0], DAYS[0])]
    assert len(result.paths) == 8 and not result.failures
    assert pipeline.metrics["crosscheck_candidates"] == 8
    assert pipeline.metrics["crosscheck_attempts"] == 2
    assert pipeline.metrics["crosschecked_shards"] == 2


def test_unavailable_sample_does_not_shift_the_next_sampling_boundary(tmp_path):
    frame, anchors = fixtures()
    primary, backup = Source(frame, primary=True), Source(frame.iloc[:0])
    pipeline = MinutePipeline(tmp_path, providers={"primary": primary, "backup": backup}, crosscheck_every=3)
    result = pipeline.collect([CODE], DAYS[0], DAYS[-1], daily=anchors)
    assert backup.calls == [(DAYS[2], DAYS[2]), (DAYS[5], DAYS[5])]
    assert len(result.paths) == 8 and not result.failures
    assert pipeline.metrics["crosscheck_attempts"] == 2
    assert pipeline.metrics["crosscheck_candidates"] == 8
