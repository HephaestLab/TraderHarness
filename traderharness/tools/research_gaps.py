"""Track queried evidence separately from market conditions; never force a trade."""

from __future__ import annotations

import json

RESEARCH_TOOLS = frozenset(
    {
        "get_business_segments",
        "get_stock_info",
        "get_valuation",
        "get_announcement_evidence",
        "get_narrative_news",
        "get_narrative_sector_summary",
        "get_narrative_market_overview",
        "get_kline",
        "get_stock_price",
        "get_fundamentals",
        "get_sector_summary",
        "get_news",
        "get_announcements",
        "get_market_overview",
    }
)


def gap_schema():
    return {
        "type": "array",
        "maxItems": 6,
        "description": "未满足的条件及查证状态；没有缺口时传 []。needs_query 必须先实际查询，不能只写下阶段再查。",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["condition", "status"],
            "properties": {
                "condition": {"type": "string", "minLength": 1, "maxLength": 300},
                "status": {
                    "type": "string",
                    "enum": ["needs_query", "data_unavailable", "waiting_market", "budget_exhausted", "resolved"],
                },
                "tool_name": {"type": "string", "enum": sorted(RESEARCH_TOOLS)},
                "stock_code": {"type": "string", "minLength": 1, "maxLength": 32},
                "sector": {"type": "string", "minLength": 1, "maxLength": 80},
                "detail": {"type": "string", "maxLength": 500},
            },
        },
    }


def _key(name, args):
    return json.dumps([name, args.get("stock_code", ""), args.get("sector", "")], ensure_ascii=False)


def record_research_check(name, args, result, ctx):
    if getattr(ctx, "tool_contract_version", None) != "v13" or name not in RESEARCH_TOOLS:
        return
    unavailable = bool(
        result.get("error")
        or result.get("success") is False
        or result.get("data_quality", {}).get("status") == "unavailable"
    )
    ctx.tool_call_cache.setdefault("_research_checks", {})[_key(name, args)] = {
        "status": "data_unavailable" if unavailable else "resolved",
        "error_code": result.get("error_code"),
    }


def validate_gaps(params, ctx):
    if getattr(ctx, "tool_contract_version", None) != "v13":
        return None
    checks = ctx.tool_call_cache.get("_research_checks", {})
    for gap in params.get("research_gaps", []):
        status = gap["status"]
        if status == "waiting_market":
            continue
        observed = checks.get(_key(gap.get("tool_name"), gap))
        if status == "resolved" and observed and observed["status"] == "resolved":
            continue
        if status == "data_unavailable" and observed and observed["status"] == "data_unavailable":
            continue
        if (
            status == "budget_exhausted"
            and observed
            and observed.get("error_code")
            in {
                "daily_tool_budget_exhausted",
                "sandbox_daily_limit_reached",
            }
        ):
            continue
        return {
            "success": False,
            "error_code": "research_gap_unchecked",
            "retryable": True,
            "error": "研究缺口尚未核验，或声明与已查询结果不一致。",
            "correction": {
                "instruction": "使用当前可用工具查询这个候选或板块，再把实际状态记为 resolved 或 data_unavailable。"
                "已有查询结果可复用；价格尚未触发用 waiting_market。不得为结束阶段而虚构不可用或交易。",
                "gap": gap,
                "observed": observed,
            },
        }
    return None


def research_protocol(ctx):
    checks = ctx.tool_call_cache.get("_research_checks", {})
    unavailable = [json.loads(key) for key, value in checks.items() if value["status"] == "data_unavailable"]
    text = (
        "\n【研究缺口处理】严格按冻结策略判定，不额外发明必须量化收入贡献等前置条件。"
        "每次结束阶段用 research_gaps 列出未满足条件（无缺口则 []）："
        "可查询但未查的 needs_query 必须先调用相应工具；有返回依据的缺失记 data_unavailable；"
        "价格或走势尚未触发记 waiting_market；已查明记 resolved。"
        "无法获得的数据不会随市场时钟推进自动补齐，同日不要反复查询同一缺失字段。"
        "主营 data_quality=partial 时按实际名称判断，不能虚构比例；unavailable 时按策略决定是否可用行业/公告证据，"
        "不足则明确放弃，不得强制交易。板块日线统计截至前一交易日，重复查询不会生成盘中资金流。"
        "需要补查时复制可用工具的原生参数；执行器若每次只接受一个工具，将并行研究拆为连续调用，完整核验后才结束阶段。"
    )
    if unavailable:
        text += "\n本日已确认不可用的查询（工具、证券、板块）：" + json.dumps(unavailable[-12:], ensure_ascii=False)
    masker = getattr(ctx, "entity_masker", None)
    return masker.mask_text(text) if masker is not None else text
