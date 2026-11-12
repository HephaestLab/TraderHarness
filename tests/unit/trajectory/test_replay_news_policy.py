"""Record the news preload contract without reinterpreting old cassettes."""

import json

import pytest

from traderharness.trajectory.bundle import ScopedReplayRecorder
from traderharness.trajectory.replay import ReplayPlayer, ReplayRecorder


@pytest.mark.parametrize("metadata", [None, {"type": "meta", "prompt_contract_version": "v13"}])
def test_undeclared_recordings_keep_original_news_cutoff(tmp_path, metadata):
    path = tmp_path / "old.jsonl"
    path.write_text(json.dumps(metadata) + "\n" if metadata else "", encoding="utf-8")

    assert ReplayPlayer(path).news_load_policy == "legacy_end_midnight_v1"


@pytest.mark.parametrize("recorder", [ReplayRecorder, lambda: ScopedReplayRecorder().recorder_for("agent")])
def test_new_single_and_scoped_recordings_declare_complete_final_day(tmp_path, recorder):
    path = tmp_path / "new.jsonl"
    recorder().save(path)

    metadata = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert metadata["news_load_policy"] == "inclusive_end_day_v2"
    assert ReplayPlayer(path).news_load_policy == "inclusive_end_day_v2"


@pytest.mark.parametrize("policy", ["unknown", None, 3])
def test_unsupported_news_contract_is_rejected_before_replay(tmp_path, policy):
    path = tmp_path / "invalid.jsonl"
    path.write_text(json.dumps({"type": "meta", "news_load_policy": policy}) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="news.*policy"):
        ReplayPlayer(path)


def test_conflicting_news_metadata_is_rejected(tmp_path):
    path = tmp_path / "conflict.jsonl"
    path.write_text("\n".join(json.dumps({"type": "meta", "news_load_policy": policy}) for policy in [
        "legacy_end_midnight_v1", "inclusive_end_day_v2",
    ]), encoding="utf-8")

    with pytest.raises(ValueError, match="news.*policy"):
        ReplayPlayer(path)
