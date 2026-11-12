"""Portable result summaries: allowlisted fields, offline HTML, Markdown, and audit manifest."""

from __future__ import annotations

import hashlib
import html
import json
import math
import zipfile
from datetime import datetime, timezone
from pathlib import Path


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (float, int, str)):
        return None
    try:
        numeric = float(value)
        return numeric if math.isfinite(numeric) else None
    except ValueError:
        return None


def _pct(value):
    return f"{value:.2f}%" if value is not None else "未提供"


def _chart(curve, initial_cash=None):
    valid = [point for point in curve if len(point) == 2 and _number(point[1]) is not None]
    if not valid:
        return "<p>有效权益点不足，未绘制曲线。</p>"
    points_with_labels = ([['初始资金', initial_cash]] if initial_cash is not None else []) + valid
    values = [_number(point[1]) for point in points_with_labels]
    if len(values) < 2:
        return "<p>有效权益点不足，未绘制曲线。</p>"
    low, high = min(values), max(values)
    span = max(high - low, abs(high) * 0.002, 1)
    bottom = (low + high - span) / 2
    points = " ".join(
        f"{24 + i * 852 / (len(values) - 1):.2f},{174 - (value - bottom) / span * 145:.2f}"
        for i, value in enumerate(values)
    )
    return (
        f'<svg viewBox="0 0 900 200" role="img" aria-label="按日结算的权益曲线">'
        '<path d="M24 180H880" stroke="#304239"/>'
        f'<polyline points="{points}" fill="none" stroke="#67e8b2" stroke-width="3"/>'
        '</svg><div class="chart-labels">'
        f'<span>{html.escape(str(points_with_labels[0][0]))}</span><span>{html.escape(str(valid[-1][0]))}</span></div>'
        f'<p class="chart-note">{"初始资金与" if initial_cash is not None else ""}'
        '逐日结算净值 · 按交易日等间距排列</p>'
    )


def export_share_package(source: Path, output: Path, *, audit=None) -> dict:
    source, output = Path(source), Path(output)
    source_bytes = source.read_bytes()
    document = json.loads(source_bytes)
    if document.get("status") != "done":
        raise ValueError("Only a complete result can be exported as a finished research summary")
    if output.exists() and any(output.iterdir()):
        raise ValueError("Share output directory must be new or empty")
    configuration = document.get("config") or {}
    codex = document.get("codex") or {}
    budget = codex.get("budget") or {}
    decision_budget = {
        key: budget[key] if type(budget.get(key)) is int and budget[key] >= 0 else None
        for key in ("accepted_calls", "max_calls")
    }
    provenance = configuration.get("provenance") or {}
    initial_cash = _number(configuration.get("initial_cash"))
    agents = []
    for agent_id, data in (document.get("agent_data") or {}).items():
        metrics = data.get("metrics") or {}
        version = ((configuration.get("agent_cards") or {}).get(agent_id) or {}).get("version_metadata") or {}
        agents.append(
            {
                "id": str(agent_id),
                "strategy_version_sha256": version.get("content_sha256"),
                "strategy_version_number": version.get("number"),
                "return_pct": _number(metrics.get("total_return_pct")),
                "max_drawdown_pct": _number(metrics.get("max_drawdown_pct")),
                "trade_count": len(data.get("trades") or []),
                "recorded_fees": sum(
                    (_number(trade.get("commission")) or 0) + (_number(trade.get("stamp_tax")) or 0)
                    for trade in data.get("trades") or []
                )
                if data.get("trades")
                else 0,
                "fees_scope": "Recorded commission and stamp tax; missing fields count as zero; impact excluded",
                "equity_curve": [
                    [str(point[0]), _number(point[1])]
                    for point in data.get("equity_curve") or []
                    if isinstance(point, (list, tuple)) and len(point) == 2
                ],
            }
        )
    if not agents:
        raise ValueError("Result contains no completed agent output")
    summary = {
        "schema": "traderharness-share-v1",
        "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "start_date": document.get("start_date"),
        "end_date": document.get("end_date"),
        "trading_days": document.get("trading_days"),
        "initial_cash": _number(configuration.get("initial_cash")),
        "mask_dates": configuration.get("mask_dates"),
        "mask_entities": configuration.get("mask_entities"),
        "entity_mask_seed": configuration.get("entity_mask_seed"),
        "metrics_contract_version": configuration.get("metrics_contract_version", 1),
        "decision_budget": decision_budget,
        "codex_model_declared": configuration.get("codex_model"),
        "model_identity_scope": "Declared host selection; inherit is not an attestation of the resolved model",
        "provenance": {
            key: provenance.get(key)
            for key in (
                "traderharness_version",
                "prompt_contract_version",
                "data_fingerprint",
                "replay_manifest_sha256",
            )
        },
        "decision_provider": "codex_host" if configuration.get("decision_provider") == "codex_host" else "recorded_run",
        "replay_recorded_passed": bool(
            codex.get("replay_verified") and (codex.get("replay_verification") or {}).get("passed")
        ),
        "strategy_compliance": "not_attested_by_summary_export",
        "agents": agents,
    }
    output.mkdir(parents=True, exist_ok=True)
    summary_path = output / "summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
    if audit is None:
        from traderharness.audit import audit_artifacts

        audit = audit_artifacts
    audit_report = audit([summary_path])
    audit_summary = {
        "passed": bool(audit_report["passed"]),
        "finding_count": audit_report["finding_count"],
        "scope": "Static entity scan of exported summary; not a performance or strategy compliance audit",
    }
    replay = "源结果记录通过" if summary["replay_recorded_passed"] else "未验证"

    def display(value):
        if value is None:
            return "未记录"
        if isinstance(value, bool):
            return "开启" if value else "关闭"
        return html.escape(str(value))

    conditions = [
        ("初始模拟资金", summary["initial_cash"]),
        ("日期 / 实体遮罩", f"{display(summary['mask_dates'])} / {display(summary['mask_entities'])}"),
        ("遮罩种子", summary["entity_mask_seed"]),
        ("Codex 模型声明", summary["codex_model_declared"]),
        ("决策调用 / 上限", f"{display(decision_budget['accepted_calls'])} / {display(decision_budget['max_calls'])}"),
        (
            "程序 / 工具合同",
            (
                f"{display(provenance.get('traderharness_version'))} / "
                f"{display(provenance.get('prompt_contract_version'))}"
            ),
        ),
        ("预载数据指纹", provenance.get("data_fingerprint")),
        ("Replay 清单哈希", provenance.get("replay_manifest_sha256")),
    ]
    conditions_html = "".join(f"<dt>{label}</dt><dd>{display(value)}</dd>" for label, value in conditions)
    period = f"{summary['start_date']} → {summary['end_date']}"
    heading = "TraderHarness · 策略实验记录"
    rows = []
    cards = []
    for agent in agents:
        identifier = html.escape(agent["id"])
        valid_equity = [point[1] for point in agent['equity_curve'] if point[1] is not None]
        closing = valid_equity[-1] if valid_equity else None
        closing_note = f"<p>期末净值：{closing:,.2f} 元" if closing is not None else "<p>期末净值未记录"
        if closing is not None and initial_cash is not None:
            closing_note += f" · 较初始资金 {closing - initial_cash:+,.2f} 元"
        closing_note += "</p>"
        cards.append(
            f'<section class="card"><p class="eyebrow">{identifier}</p><div class="metrics">'
            f"<div><span>累计收益</span><strong>{_pct(agent['return_pct'])}</strong></div>"
            f"<div><span>最大回撤（日终采样）</span><strong>{_pct(agent['max_drawdown_pct'])}</strong></div>"
            f"<div><span>成交笔数</span><strong>{agent['trade_count']}</strong></div></div>"
            f"{closing_note}{_chart(agent['equity_curve'], initial_cash)}"
            f"<p>已记录佣金与印花税合计：{agent['recorded_fees']:.2f} 元</p>"
            f"<p>冻结版本 SHA-256<br><code>{display(agent['strategy_version_sha256'])}</code></p></section>"
        )
        rows.append(
            f"| {agent['id'].replace('|', ' ')} | {_pct(agent['return_pct'])} | "
            f"{_pct(agent['max_drawdown_pct'])} | {agent['trade_count']} |"
        )
    note = (
        "这是历史模拟的环境记录。重放复现、实体扫描与策略合规是不同检查；"
        "本摘要不认证策略有效，也不代表未来表现。日终采样的回撤可能低于盘中回撤。"
    )
    if summary["metrics_contract_version"] != 2:
        note += " 旧版统计可能漏计初始资金至首日结算的回撤与亏损；本包保留原始数值，须另行逐日核算。"
    css = """body{margin:0;background:#0b1210;color:#edf6f1;font:16px/1.7 system-ui,sans-serif}
main{max-width:980px;margin:auto;padding:48px 24px}h1{font-size:clamp(30px,5vw,50px);line-height:1.2}
.eyebrow{color:#67e8b2;font-size:13px;letter-spacing:.08em}p,span,small{color:#a2b1aa}
.card{background:#111e18;border:1px solid #2a3d32;border-radius:16px;padding:28px;margin:24px 0}
.metrics{display:grid;grid-template-columns:repeat(3,1fr);gap:20px}.metrics span{display:block;font-size:13px}
strong{font-size:28px;display:block}svg{width:100%;margin-top:20px}code{word-break:break-all;font-size:12px}
.chart-labels{display:flex;justify-content:space-between;font-size:12px}.chart-note{font-size:12px}
dt{color:#a2b1aa;font-size:13px;margin-top:12px}dd{margin:0;overflow-wrap:anywhere}.eyebrow{overflow-wrap:anywhere}
footer{border-top:1px solid #2a3d32;padding-top:20px}a{color:#67e8b2}
@media(max-width:520px){main{padding:28px 16px}.card{padding:18px}.metrics{gap:8px}strong{font-size:22px}}
@media print{body{background:white;color:#14271c}.card{background:white}p,span,small{color:#345044}}"""
    page = (
        f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" '
        f'content="width=device-width,initial-scale=1"><title>{heading}</title><style>{css}</style>'
        f'<main><p class="eyebrow">RESEARCH YOU CAN REPLAY</p><h1>{heading}</h1><p>{html.escape(period)} · '
        f'{display(summary["trading_days"])} 个交易日 · 模拟资金</p>{"".join(cards)}<section class="card">'
        f"<h2>实验条件与来源</h2><dl>{conditions_html}</dl><p>inherit 表示沿用宿主选择，不是已核实的模型身份。"
        '完整策略、行情和 replay 录制不在摘要包中；复现所需输入见 reproduce.md。</p></section><section class="card">'
        f"<h2>验证边界</h2><p>重放：{replay} · 分享摘要实体扫描：{audit_summary['finding_count']} 项发现</p>"
        f"<p>{note}</p><p>策略逐笔合规：本摘要未验证，请结合完整复盘。</p></section><footer>"
        f"<p>来源 SHA-256<br><code>{summary['source_sha256']}</code></p>"
        '<p>由 <a href="https://github.com/HephaestLab/TraderHarness">TraderHarness</a> 生成 · '
        "可离线打开，与 Markdown 和清单一起分享。</p></footer></main></html>"
    )
    (output / "index.html").write_text(page, encoding="utf-8")
    markdown = (
        f"# {heading}\n\n{period}，{summary['trading_days']} 个交易日。\n\n"
        "| 策略版本 | 累计收益 | 最大回撤（日终） | 成交笔数 |\n|---|---:|---:|---:|\n"
        + "\n".join(rows)
        + f"\n\n重放：{replay}。摘要实体扫描：{audit_summary['finding_count']} 项发现。\n\n"
        + note
        + "\n\n## 实验条件与来源\n\n"
        + "\n".join(f"- {label}：{value if value is not None else '未记录'}" for label, value in conditions)
        + "\n\ninherit 表示沿用宿主选择；本摘要不核实最终模型身份。"
        + "\n\n策略逐笔合规：本摘要未验证。\n\n来源 SHA-256："
        + summary["source_sha256"]
        + "\n"
    )
    (output / "report.md").write_text(markdown, encoding="utf-8")
    (output / "reproduce.md").write_text(
        "# 如何复现这份记录\n\n"
        "本包可以离线阅读，但不是完整 replay 输入。summary.json 保存来源哈希、冻结策略哈希、"
        "区间、初始资金、遮罩和可用的程序/数据指纹；未记录的字段保持为空，不用导出时的环境补写历史。\n\n"
        "1. 向作者取得经过审计的完整实验/replay 包和匹配版本的运行程序。"
        "完整包可能包含私有策略与决策，须另行检查后分享。\n"
        "2. 按数据指南准备相同版本的 canonical 数据，并核对来源、replay 清单和预载数据指纹（若原运行有记录）。\n"
        "3. 在 Codex 中要求 TraderHarness Skill：读取该 replay 清单，"
        "用相同冻结卡片、区间、资金、遮罩及工具合同进行无模型重放，"
        "比较全部成交、净值和条件单。不要把一次新的模型决策运行当作确定性重放。\n"
        "4. 对完整结果与录制运行 `traderharness audit ARTIFACT`，并逐笔复核策略条款和当时实际可见的证据。\n\n"
        "recorded_fees 仅汇总成交中已记录的佣金与印花税；缺字段按零汇总，不能推断未记录成本。"
        "日终净值未覆盖所有盘中回撤，也不包含市场冲击。\n",
        encoding="utf-8",
    )
    manifest = {
        "schema": "traderharness-share-v1",
        "source_sha256": summary["source_sha256"],
        "audit": audit_summary,
        "files": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(output.iterdir())
            if path.is_file()
        },
    }
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    archive = output / "traderharness-result.zip"
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as zipped:
        for path in sorted(output.iterdir()):
            if path.is_file() and path != archive:
                zipped.write(path, path.name)
    return {
        "success": True,
        "source_sha256": summary["source_sha256"],
        "directory": str(output.resolve()),
        "html": str((output / "index.html").resolve()),
        "archive": str(archive.resolve()),
        "audit": audit_summary,
    }
