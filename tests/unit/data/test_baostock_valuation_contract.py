"""Raw valuation corruption must remain distinguishable from genuine missing data."""

import pandas as pd
import pytest

from traderharness.data.update_providers import parse_baostock_valuation_rows
from traderharness.data.valuation_source import _daily_valuation


def parse(kind, **changes):
    row = dict(date='2026-09-11', code='sz.000001', turn='1.2', peTTM='-2',
               pbMRQ='1', psTTM='0.5', isST='0')
    row.update(changes)
    if kind == 'range':
        return parse_baostock_valuation_rows('000001', [list(row.values())])
    row['stock_code'] = '000001'
    return _daily_valuation(pd.DataFrame([row]))


@pytest.mark.parametrize('kind', ['daily', 'range'])
@pytest.mark.parametrize('field', ['turn', 'peTTM', 'pbMRQ', 'psTTM'])
@pytest.mark.parametrize('bad', ['garbage', 'NaN', float('inf')])
def test_nonempty_invalid_numeric_raw_fields_are_rejected(kind, field, bad):
    with pytest.raises(ValueError):
        parse(kind, **{field: bad})


@pytest.mark.parametrize('kind', ['daily', 'range'])
@pytest.mark.parametrize('bad', ['2', 'unknown', 'False'])
def test_unknown_nonempty_st_cannot_become_false(kind, bad):
    with pytest.raises(ValueError):
        parse(kind, isST=bad)


@pytest.mark.parametrize('kind', ['daily', 'range'])
@pytest.mark.parametrize('missing', [None, '', '  '])
def test_real_missing_ratios_and_st_are_preserved(kind, missing):
    frame = parse(kind, peTTM=missing, isST=missing)
    assert pd.isna(frame.pe_ttm.iloc[0]) and pd.isna(frame.is_st.iloc[0])
    assert str(frame.is_st.dtype) == 'boolean'
    assert frame.turn.iloc[0] == 1.2


@pytest.mark.parametrize('kind', ['daily', 'range'])
@pytest.mark.parametrize('raw,expected', [('0', False), ('1', True), (0, False), (1, True)])
def test_valid_st_and_negative_ratios_remain_exact(kind, raw, expected):
    frame = parse(kind, isST=raw)
    assert bool(frame.is_st.iloc[0]) is expected and frame.pe_ttm.iloc[0] == -2


@pytest.mark.parametrize('wrong', ['sh.600000', 'sh.000001', None])
def test_range_response_identity_must_match_requested_security(wrong):
    with pytest.raises(ValueError):
        parse('range', code=wrong)
