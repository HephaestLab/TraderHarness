"""Frozen, honestly labelled offline-rule demo under the current PIT policy."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from importlib.resources import files
from pathlib import Path

from traderharness.core.runner import BacktestRunner, RunConfig

DEMO_AGENT_ID = "pit-fixed-policy"


def demo_spec() -> dict:
    return json.loads(files("traderharness.demo").joinpath("fixed_rule_pit_v1.json").read_text(encoding="utf-8"))


def demo_request_values() -> dict:
    spec = demo_spec()
    return {
        key: spec[key]
        for key in (
            "start_date", "end_date", "initial_cash", "mask_dates", "mask_entities", "entity_mask_seed"
        )
    } | {"agents": [DEMO_AGENT_ID], "replay": True}


class FixedRuleDemoRunner(BacktestRunner):
    def _persisted_config(self) -> dict:
        config = super()._persisted_config()
        config["provenance"].update(demo_spec()["provenance"])
        return config


def build_demo_runner(request) -> BacktestRunner:
    expected = demo_request_values()
    if any(getattr(request, key) != value for key, value in expected.items()):
        raise ValueError("固定规则演示必须使用录制时的日期、资金、遮罩和策略配置。")
    spec = demo_spec()
    cassette = Path(str(files("traderharness.demo").joinpath(spec["cassette"])))
    if hashlib.sha256(cassette.read_bytes()).hexdigest() != spec["cassette_sha256"]:
        raise ValueError("固定规则演示录制文件校验失败，请重新安装项目。")
    return FixedRuleDemoRunner(
        RunConfig(
            start_date=date.fromisoformat(spec["start_date"]),
            end_date=date.fromisoformat(spec["end_date"]),
            initial_cash=spec["initial_cash"],
            agents=spec["agents"],
            mask_dates=spec["mask_dates"],
            mask_entities=spec["mask_entities"],
            entity_mask_seed=spec["entity_mask_seed"],
            entity_mask_style=spec["entity_mask_style"],
            replay_path=cassette,
        )
    )
