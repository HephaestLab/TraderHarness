"""Versioned, in-memory resolution of Agent-authored security identifiers.

This boundary does not unmask identifiers or grant access to data. Callers keep
their existing unmasking, visibility, and point-in-time checks.
"""

from __future__ import annotations

import re
from typing import Any

EXACT_V1 = "exact_v1"
UNMASKED_EXCHANGE_SUFFIX_V2 = "unmasked_exchange_suffix_v2"
SECURITY_RESOLUTION_POLICIES = frozenset({EXACT_V1, UNMASKED_EXCHANGE_SUFFIX_V2})

_EXCHANGE_SUFFIX = re.compile(r"([0-9]{6})\.(SH|SZ|BJ)")


def resolve_security_code(ctx: Any, value: Any, *, policy: str | None = None) -> Any:
    """Resolve supported suffix syntax only in an explicitly unmasked universe.

    Legacy contexts retain exact lookup. A saved policy, rather than replay
    mode, selects behavior, so a new recording follows the same path on replay.
    Unknown identifiers pass unchanged to the existing unavailable-data checks.
    """
    selected = getattr(ctx, "security_resolution_policy", EXACT_V1) if policy is None else policy
    if not isinstance(selected, str) or selected not in SECURITY_RESOLUTION_POLICIES:
        raise ValueError(f"unsupported security_resolution_policy: {selected!r}")
    if selected == EXACT_V1 or getattr(getattr(ctx, "entity_masker", None), "enabled", False):
        return value
    if not isinstance(value, str):
        return value
    match = _EXCHANGE_SUFFIX.fullmatch(value)
    if match is None:
        return value
    code, exchange = match.groups()
    if code.startswith(("600", "601", "603", "605", "688", "689")):
        expected_exchange = "SH"
    elif code.startswith(("000", "001", "002", "003", "300", "301", "302")):
        expected_exchange = "SZ"
    elif code.startswith(("4", "8", "920")):
        expected_exchange = "BJ"
    else:
        return value
    if exchange != expected_exchange or code not in getattr(ctx, "preloaded_daily", {}):
        return value
    return code
