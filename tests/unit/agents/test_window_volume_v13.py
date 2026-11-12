from types import SimpleNamespace

import pandas as pd

from traderharness.agents.loop import AgentLoop
from traderharness.core.entity_masking import EntityMasker


def test_six_digit_volume_is_preserved_but_security_identity_is_masked():
    masker = EntityMasker(["600001", "600804"], style="opaque", safe_egress=True, preserve_quantities=True)
    frame = pd.DataFrame([{"open": 10.37, "high": 10.43, "low": 10.36, "close": 10.42, "volume": 600804}])
    text = AgentLoop._format_window_klines(
        {"600001": frame}, "窗口", ctx=SimpleNamespace(entity_masker=masker, tool_contract_version="v13")
    )
    assert "600804股" in text
    assert masker.mask_code("600001") + ":" in text
    assert "600001:" not in text
