"""Immutable input policies shared by recording, execution, and replay.

An absent declaration in an existing recording means the original behavior.
Creation defaults never reinterpret an old cassette or recovered session.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

LEGACY_POLICIES = {
    'security_resolution_policy': 'exact_v1',
    'phase_input_policy': 'recorded_messages_v1',
}
CURRENT_POLICIES = {
    'security_resolution_policy': 'unmasked_exchange_suffix_v2',
    'phase_input_policy': 'phase_visible_context_v2',
}
POLICY_FIELDS = tuple(LEGACY_POLICIES)


def policy_declarations(value: Mapping[str, Any] | None) -> dict[str, str]:
    """Read explicit declarations without treating absent config fields as new."""
    if value is None:
        return {}
    result = {}
    for key in POLICY_FIELDS:
        if key not in value or value[key] is None:
            continue
        selected = value[key]
        if not isinstance(selected, str) or selected not in {
            LEGACY_POLICIES[key], CURRENT_POLICIES[key]
        }:
            raise ValueError(f'Unsupported execution policy {key}: {selected!r}')
        result[key] = selected
    return result


def resolve_recording_policies(
    *, saved_config: Mapping[str, Any] | None = None,
    manifest: Mapping[str, Any] | None = None,
    cassette_meta: Mapping[str, Any] | None = None,
    creating_new: bool = False,
) -> dict[str, str]:
    """Resolve matching persisted declarations before the first model request."""
    explicit = policy_declarations(saved_config)
    recordings = []
    for source in (manifest, cassette_meta):
        if source is not None:
            recordings.append({**LEGACY_POLICIES, **policy_declarations(source)})
    if recordings:
        selected = recordings[0]
        if any(item != selected for item in recordings[1:]):
            raise ValueError('Recording execution policy conflict between manifest and cassette')
        if any(selected[key] != item for key, item in explicit.items()):
            raise ValueError('Execution policy conflict between configuration and recording')
        return dict(selected)
    return {**(CURRENT_POLICIES if creating_new else LEGACY_POLICIES), **explicit}


def comparable_policy_config(
    value: Mapping[str, Any], *, defaults: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare idempotent requests in memory; never rewrite saved legacy bytes."""
    prior = {**LEGACY_POLICIES, **policy_declarations(defaults)}
    return {**value, **prior, **policy_declarations(value)}
