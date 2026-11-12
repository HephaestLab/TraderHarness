"""Versioned security input resolution preserves recording and mask boundaries."""

from datetime import date
from decimal import Decimal
from importlib import import_module
from types import SimpleNamespace

import pandas as pd
import pytest

from traderharness.core.entity_masking import EntityMasker
from traderharness.core.portfolio import Portfolio
from traderharness.tools.registry import ToolContext


def _resolve(ctx, value, **kwargs):
    return import_module("traderharness.tools.security_resolution").resolve_security_code(ctx, value, **kwargs)


def _ctx(**kwargs):
    return ToolContext(
        current_date=date(2024, 3, 4),
        current_phase="pre_market",
        portfolio=Portfolio(Decimal("1000000")),
        initial_cash=Decimal("1000000"),
        preloaded_daily={code: pd.DataFrame() for code in ("688041", "300014", "920001")},
        **kwargs,
    )


def test_context_defaults_preserve_legacy_policy_and_have_no_market_scope():
    ctx = _ctx()
    assert ctx.security_resolution_policy == "exact_v1"
    assert ctx.phase_input_policy == "recorded_messages_v1"
    assert ctx.phase_market_scope_codes == []
    assert ctx.phase_market_scope_reason == ""
    assert ctx.phase_market_as_of is None
    assert ctx.execution_epoch_id is None
    assert ctx.execution_epoch_sha256 is None
    ctx.phase_market_scope_codes.append("688041")
    assert _ctx().phase_market_scope_codes == []


@pytest.mark.parametrize("replay_mode", [False, True])
@pytest.mark.parametrize("value,canonical", [("688041.SH", "688041"), ("300014.SZ", "300014"), ("920001.BJ", "920001")])
def test_policy_not_replay_mode_selects_suffix_resolution(replay_mode, value, canonical):
    ctx = _ctx(replay_mode=replay_mode)
    assert _resolve(ctx, value, policy="exact_v1") == value
    assert _resolve(ctx, value, policy="unmasked_exchange_suffix_v2") == canonical
    assert _resolve(ctx, canonical, policy="unmasked_exchange_suffix_v2") == canonical


@pytest.mark.parametrize("value", [
    "688041.SZ", "300014.SH", "920001.SH", "688999.SH", "688041.sh", "SH688041",
    "688041.SH.extra", " 688041.SH", "900001.SH", None, 688041,
])
def test_suffix_policy_never_guesses_exchange_alias_or_missing_security(value):
    assert _resolve(_ctx(), value, policy="unmasked_exchange_suffix_v2") == value


@pytest.mark.parametrize("style", ["opaque", "permutation"])
def test_enabled_mask_does_not_gain_suffix_visibility(style):
    masker = EntityMasker(["688041", "300014", "920001"], seed=7, enabled=True, style=style)
    ctx = _ctx(entity_masker=masker)
    for value in ("688041.SH", "300014.SZ", "920001.BJ", masker.mask_code("688041")):
        assert _resolve(ctx, value, policy="unmasked_exchange_suffix_v2") == value


def test_missing_legacy_context_field_is_exact_and_unknown_policy_fails_closed():
    ctx = SimpleNamespace(preloaded_daily={"688041": pd.DataFrame()}, entity_masker=None)
    assert _resolve(ctx, "688041.SH") == "688041.SH"
    with pytest.raises(ValueError, match="security_resolution_policy"):
        _resolve(ctx, "688041.SH", policy="future_unknown_policy")
