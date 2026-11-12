from datetime import date
from decimal import Decimal

from traderharness.core.checkpoint import write_checkpoint


def test_web_progress_uses_committed_equity_and_refreshes_after_next_settlement(tmp_path):
    from traderharness.codex.web_progress import read_web_progress

    path = tmp_path / "engine-checkpoint.json"
    assert read_web_progress(path, 1000) is None
    engine = {
        "completed_days": 1, "completed_date": date(2024, 3, 14),
        "agents": {"a": {"bus": {"total_days": 2, "portfolio": {
            "equity_history": [(date(2024, 3, 14), Decimal("990"))],
            "positions": {"secret": "not a progress field"},
        }}}},
    }
    write_checkpoint(path, {"engine": engine})
    first = read_web_progress(path, 1000)
    assert first["completed_days"] == 1 and first["total_days"] == 2
    assert first["equity"]["a"] == [["2024-03-14", 990.0]]
    assert first["returns_pct"] == {"a": -1.0}
    assert "secret" not in str(first)
    first["equity"]["a"].clear()
    assert read_web_progress(path, 1000)["equity"]["a"]
    engine["completed_days"] = 2
    engine["completed_date"] = date(2024, 3, 15)
    engine["agents"]["a"]["bus"]["portfolio"]["equity_history"].append((date(2024, 3, 15), Decimal("1010")))
    write_checkpoint(path, {"engine": engine})
    second = read_web_progress(path, 1000)
    assert second["completed_days"] == 2 and len(second["equity"]["a"]) == 2
    assert second["returns_pct"] == {"a": 1.0}
    path.write_text("broken checkpoint", encoding="utf-8")
    assert read_web_progress(path, 1000)["error"]
