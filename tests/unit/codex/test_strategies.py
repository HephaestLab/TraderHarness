import pytest


def test_versions_are_immutable_and_differences_do_not_change_parent(tmp_path):
    from traderharness.agents.agent_card import load_card, save_card
    from traderharness.codex.strategies import StrategyStore

    store = StrategyStore(tmp_path)
    first = store.create(
        {
            "id": "volume-breakout",
            "name": "Volume breakout",
            "persona": "Buy confirmed volume expansion; exit on invalidation.",
        }
    )
    second = store.create(
        {"persona": "Require a successful retest before entry."},
        parent_id=first["card"]["id"],
        hypothesis="A retest could filter failed breakouts",
    )
    assert first["card"]["id"] != second["card"]["id"]
    assert len(store.versions("volume-breakout")) == 2
    changes = store.compare(first["card"]["id"], second["card"]["id"])
    assert changes["changes"] == [
        {"field": "persona", "before": first["card"]["persona"], "after": second["card"]["persona"]}
    ]
    original = load_card(first["card"]["id"], tmp_path)
    original.persona = "accidental overwrite"
    with pytest.raises(ValueError, match="immutable"):
        save_card(original, tmp_path)
    assert store.get(first["card"]["id"])["card"]["persona"] == first["card"]["persona"]


def test_version_store_checks_snapshot_integrity(tmp_path):
    import json

    from traderharness.codex.strategies import StrategyStore

    store = StrategyStore(tmp_path)
    saved = store.create({"id": "test-strategy", "name": "Test", "persona": "stay in cash"})
    path = tmp_path / (saved["card"]["id"] + ".json")
    changed = json.loads(path.read_text(encoding="utf-8"))
    changed["persona"] = "changed without a version"
    path.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(ValueError, match="integrity"):
        store.get(saved["card"]["id"])
