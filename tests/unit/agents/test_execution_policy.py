"""Recording policy is immutable and independent of replay mode or current defaults."""
import pytest


def resolve(**kwargs):
    from traderharness.agents.execution_policy import resolve_recording_policies
    return resolve_recording_policies(**kwargs)


LEGACY = {'security_resolution_policy': 'exact_v1', 'phase_input_policy': 'recorded_messages_v1'}
CURRENT = {
    'security_resolution_policy': 'unmasked_exchange_suffix_v2',
    'phase_input_policy': 'phase_visible_context_v2',
}


def test_unmarked_saved_recording_uses_legacy_even_when_creating_defaults_change():
    assert resolve(manifest={}, creating_new=True) == LEGACY


def test_new_creation_explicitly_selects_current_policy_pair():
    assert resolve(creating_new=True) == CURRENT


def test_current_recording_replay_keeps_both_current_behaviors():
    assert resolve(manifest=CURRENT, cassette_meta=CURRENT) == CURRENT


def test_unmarked_scope_cannot_silently_replay_current_manifest_as_legacy():
    with pytest.raises(ValueError, match='conflict'):
        resolve(manifest=CURRENT, cassette_meta={})


def test_explicit_config_cannot_override_recorded_policy():
    with pytest.raises(ValueError, match='conflict'):
        resolve(saved_config=LEGACY, manifest=CURRENT)


@pytest.mark.parametrize('bad', ['unknown', '', 2, True, ['exact_v1']])
def test_invalid_policy_declarations_reject_before_execution(bad):
    with pytest.raises(ValueError, match='policy'):
        resolve(manifest={**CURRENT, 'security_resolution_policy': bad})


def test_original_config_idempotency_is_compared_without_rewriting_legacy_files():
    from traderharness.agents.execution_policy import comparable_policy_config
    original = {'initial_cash': 1000000, 'agents': ['original']}
    request = {**original, 'security_resolution_policy': None, 'phase_input_policy': None}
    before = dict(original)
    assert comparable_policy_config(request, defaults=original) == comparable_policy_config(original)
    assert original == before


def test_idempotent_current_request_inherits_saved_policy_only_when_unspecified():
    from traderharness.agents.execution_policy import comparable_policy_config
    previous = {'initial_cash': 1000000, **CURRENT}
    request = {'initial_cash': 1000000, 'security_resolution_policy': None, 'phase_input_policy': None}
    assert comparable_policy_config(request, defaults=previous) == previous
    assert comparable_policy_config({**request, **LEGACY}, defaults=previous) != previous
