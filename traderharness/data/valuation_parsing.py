"""Strict raw BaoStock valuation fields shared by day and range responses."""

import numpy as np
import pandas as pd


def parse_baostock_valuation_fields(frame):
    value = frame.copy()
    for name in ('turn', 'peTTM', 'pbMRQ', 'psTTM'):
        raw = value[name]
        missing = raw.isna() | raw.astype('string').str.strip().eq('').fillna(False)
        numeric = pd.to_numeric(raw.mask(missing), errors='coerce')
        if ((~missing & numeric.isna()) | (~np.isfinite(numeric) & numeric.notna())).any():
            raise ValueError(f'BaoStock valuation {name} contains invalid numeric text or infinity')
        value[name] = numeric
    raw = value['isST']
    text = raw.astype('string').str.strip()
    missing = raw.isna() | text.eq('').fillna(False)
    zero = (text.eq('0') | raw.eq(0)).fillna(False)
    one = (text.eq('1') | raw.eq(1)).fillna(False)
    if (~missing & ~zero & ~one).any():
        raise ValueError('BaoStock valuation isST must be 0, 1 or genuinely missing')
    status = pd.Series(pd.NA, index=raw.index, dtype='boolean')
    status.loc[zero] = False
    status.loc[one] = True
    value['isST'] = status
    return value
