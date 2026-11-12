import json
import time
from datetime import date

import pytest

from tests.unit.data.test_minute_conflict_evidence import CODE, DAY, Source, fixtures
from traderharness.data.errors import CancelledError
from traderharness.data.minute_pipeline import MinutePipeline


class JobCancelled(CancelledError):  # noqa: N818 - Exercise an application-specific cancellation subtype.
    pass


class CancelSource:
    quality_source = "baostock"

    def __init__(self, error):
        self.error = error

    def fetch(self, *args):
        raise self.error("user stopped the job")


@pytest.mark.parametrize("error", [CancelledError, JobCancelled])
@pytest.mark.parametrize("crosscheck", [False, True])
def test_user_cancellation_keeps_checkpoint_and_does_not_change_supplier_health(tmp_path, error, crosscheck):
    second = date(2026, 10, 12)
    frame, anchor = fixtures([DAY, second])
    primary = Source(frame, "sina")
    primary.canonical_primary = True
    cache = tmp_path / ".minute_shards"
    cache.mkdir()
    real_cooldown = time.time() + 3600
    old_expired = time.time()-1
    (cache / "suppliers.json").write_text(json.dumps({
        "cancelled": dict(consecutive_errors=1, cooldown_until=old_expired),
        "unrelated": dict(cooldown_until=real_cooldown, last_error="real transport failure"),
    }), encoding="utf-8")
    if not crosscheck:
        MinutePipeline(tmp_path, providers={"primary": primary}, crosscheck_every=0).collect(
            [CODE], DAY, DAY, daily=anchor)
    providers = {"primary": primary, "cancelled": CancelSource(error)} if crosscheck else {
        "cancelled": CancelSource(error)}
    pipeline = MinutePipeline(tmp_path, providers=providers, crosscheck_every=2)
    with pytest.raises(error, match="user stopped"):
        pipeline.collect([CODE], DAY, second, daily=anchor)
    assert (cache / f"{CODE}_{DAY}_{DAY}.parquet").is_file()
    assert not (cache / f"{CODE}_{second}_{second}.parquet").exists()
    health = json.loads((cache / "suppliers.json").read_text(encoding="utf-8"))
    assert health["cancelled"]["errors"] == 0
    assert health["cancelled"]["consecutive_errors"] == 1
    assert health["cancelled"]["cooldown_until"] == old_expired
    assert health["unrelated"]["cooldown_until"] == real_cooldown
    assert health["cancelled"]["last_outcome"] != "provider_error"
    assert not list((cache / "rejected").glob("*.json"))
