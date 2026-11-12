"""Versioned final-day news preloads for fresh runs and immutable recordings."""

LEGACY_NEWS_LOAD_POLICY = "legacy_end_midnight_v1"
CURRENT_NEWS_LOAD_POLICY = "inclusive_end_day_v2"


def validate_news_load_policy(policy):
    if not isinstance(policy, str) or policy not in (LEGACY_NEWS_LOAD_POLICY, CURRENT_NEWS_LOAD_POLICY):
        raise ValueError(f"Unsupported news load policy: {policy!r}")
    return policy
