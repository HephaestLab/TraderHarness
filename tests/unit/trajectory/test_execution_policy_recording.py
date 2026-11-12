"""Persist input policy identity without reinterpreting legacy recording bytes."""

import json
from datetime import date

import pytest

from traderharness.trajectory.bundle import ReplayBundleManifest, ScopedReplayPlayer, ScopedReplayRecorder
from traderharness.trajectory.replay import ReplayMismatchError, ReplayPlayer, ReplayRecorder

CURRENT = {
    "security_resolution_policy": "unmasked_exchange_suffix_v2",
    "phase_input_policy": "phase_visible_context_v2",
}
LEGACY = {"security_resolution_policy": "exact_v1", "phase_input_policy": "recorded_messages_v1"}
MESSAGES = [{"role": "user", "content": "exact own phase input"}]
OUTPUT = {"role": "assistant", "content": "hold"}


def _manifest(**kwargs):
    return ReplayBundleManifest(start_date=date(2024, 3, 4), end_date=date(2024, 3, 4),
                                prompt_contract_version="v13", **kwargs)


def test_legacy_bytes_and_absent_declarations_remain_legacy(tmp_path):
    plain = tmp_path / "plain.jsonl"
    # Frozen pre-policy bytes are fixtures. A newly created recorder now
    # declares its news preload policy, so it cannot stand in for old bytes.
    plain.write_bytes(b"")
    player = ReplayPlayer(plain)
    assert plain.read_bytes() == b""
    assert player.execution_policy_declarations == {}
    assert {key: getattr(player, key) for key in LEGACY} == LEGACY
    meta_path = tmp_path / "prompt.jsonl"
    expected_meta = {"type": "meta", "schema_version": 1, "prompt_contract_version": "v13",
                     "entity_mask_style": "permutation", "metrics_contract_version": 2}
    meta_path.write_bytes((json.dumps(expected_meta, ensure_ascii=False) + "\n").encode())
    assert ReplayPlayer(meta_path).news_load_policy == "legacy_end_midnight_v1"
    assert meta_path.read_bytes() == (json.dumps(expected_meta, ensure_ascii=False) + "\n").encode()
    manifest = _manifest()
    assert not (set(LEGACY) & manifest.to_dict().keys())
    bundle = tmp_path / "legacy_bundle"
    (bundle / "agents").mkdir(parents=True)
    manifest.save(bundle / "manifest.json")
    old_cassette = bundle / "agents/old.jsonl"
    old_cassette.write_bytes(b"")
    assert ScopedReplayPlayer(bundle).scope("old").news_load_policy == "legacy_end_midnight_v1"
    assert old_cassette.read_bytes() == b""


def test_explicit_single_cassette_policy_and_prompt_roundtrip(tmp_path):
    path = tmp_path / "new.jsonl"
    recorder = ReplayRecorder(prompt_contract_version="v13", **CURRENT)
    recorder.record_llm_call(messages=MESSAGES, tools=[], output=OUTPUT)
    recorder.save(path)
    player = ReplayPlayer(path)
    assert player.execution_policy_declarations == CURRENT
    assert {key: getattr(player, key) for key in CURRENT} == CURRENT
    assert player.prompt_contract_version == "v13"
    with pytest.raises(ReplayMismatchError):
        player.require_response(messages=[{"role": "user", "content": "changed input"}], tools=[])
    assert player.require_response(messages=MESSAGES, tools=[]) == OUTPUT
    player.assert_consumed()


def test_manifest_policy_propagates_to_each_scope_before_saving(tmp_path):
    bundle = tmp_path / "bundle"
    recorder = ScopedReplayRecorder(**CURRENT)
    for scope in ("executor", "advisor"):
        recorder.scope(scope).record_llm_call(messages=MESSAGES, tools=[], output=OUTPUT)
    recorder.save_bundle(bundle, _manifest(**CURRENT))
    loaded = ReplayBundleManifest.load(bundle / "manifest.json")
    assert loaded.execution_policy_declarations == CURRENT
    player = ScopedReplayPlayer(bundle)
    for scope in ("executor", "advisor"):
        current = player.scope(scope)
        assert current.execution_policy_declarations == CURRENT
        assert current.prompt_contract_version == "v13"
        assert current.require_response(messages=MESSAGES, tools=[]) == OUTPUT
    player.assert_all_consumed()


def test_manifest_scope_policy_conflict_rejects_before_any_response(tmp_path):
    manifest = _manifest().to_dict()
    manifest.update(CURRENT)
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), "utf-8")
    agents = tmp_path / "agents"
    agents.mkdir()
    # Absence of declarations is the legacy policy, not permission to inherit v2 on playback.
    ReplayRecorder().save(agents / "old.jsonl")
    with pytest.raises(ValueError, match="policy conflict"):
        ScopedReplayPlayer(tmp_path)


@pytest.mark.parametrize("unknown_location", ["manifest", "later_scope"])
def test_unknown_policy_rejects_before_any_response(tmp_path, unknown_location):
    manifest = _manifest().to_dict()
    manifest.update(CURRENT)
    if unknown_location == "manifest":
        manifest["phase_input_policy"] = "unrecognized_future_policy"
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), "utf-8")
    agents = tmp_path / "agents"
    agents.mkdir()
    recorder = ReplayRecorder(**CURRENT)
    recorder.record_llm_call(messages=MESSAGES, tools=[], output=OUTPUT)
    recorder.save(agents / "a_valid.jsonl")
    if unknown_location == "later_scope":
        invalid = {"type": "meta", **CURRENT, "phase_input_policy": "unrecognized_future_policy"}
        (agents / "z_bad.jsonl").write_text(json.dumps(invalid) + "\n", "utf-8")
    with pytest.raises(ValueError, match="Unsupported execution policy"):
        ScopedReplayPlayer(tmp_path)


def test_save_bundle_validates_all_declarations_before_creating_output(tmp_path):
    recorder = ScopedReplayRecorder()
    recorder.scope("a_unset")
    recorder.recorder_for("z_explicit_legacy").security_resolution_policy = "exact_v1"
    bundle = tmp_path / "conflict"
    with pytest.raises(ValueError, match="policy conflict"):
        recorder.save_bundle(bundle, _manifest(**CURRENT))
    assert not bundle.exists()


def test_explicit_manifest_initializes_unset_scope_policies(tmp_path):
    recorder = ScopedReplayRecorder()
    recorder.scope("executor")
    recorder.save_bundle(tmp_path, _manifest(**CURRENT))
    player = ScopedReplayPlayer(tmp_path).scope("executor")
    assert player.execution_policy_declarations == CURRENT
    assert player.prompt_contract_version == "v13"


def test_single_player_configuration_cannot_override_recorded_policy(tmp_path):
    path = tmp_path / "recorded.jsonl"
    ReplayRecorder(**CURRENT).save(path)
    assert ReplayPlayer(path, **CURRENT).execution_policy_declarations == CURRENT
    with pytest.raises(ValueError, match="policy conflict"):
        ReplayPlayer(path, **LEGACY)


def test_absent_recording_policy_cannot_inherit_new_caller_default(tmp_path):
    path = tmp_path / "old.jsonl"
    ReplayRecorder().save(path)
    with pytest.raises(ValueError, match="policy conflict"):
        ReplayPlayer(path, **CURRENT)


def test_repeated_metadata_cannot_change_policy_mid_cassette(tmp_path):
    path = tmp_path / "drift.jsonl"
    path.write_text("\n".join(json.dumps({"type": "meta", **policy}) for policy in (CURRENT, LEGACY)), "utf-8")
    with pytest.raises(ValueError, match="policy conflict"):
        ReplayPlayer(path)


def test_prevalidated_but_unused_scope_does_not_change_consumption_tracking(tmp_path):
    recorder = ScopedReplayRecorder(**CURRENT)
    for scope in ("selected", "unused"):
        recorder.scope(scope).record_llm_call(messages=MESSAGES, tools=[], output=OUTPUT)
    recorder.save_bundle(tmp_path, _manifest(**CURRENT))
    player = ScopedReplayPlayer(tmp_path, **CURRENT)
    player.scope("selected").require_response(messages=MESSAGES, tools=[])
    player.assert_all_consumed()
