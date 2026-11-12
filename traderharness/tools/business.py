"""主营业务构成查询工具 — get_business_segments，按 pub_date 历史对齐。"""

from __future__ import annotations

from traderharness.tools.contracts import is_current_contract
from traderharness.tools.registry import ToolContext, ToolDefinition


async def handle_get_business_segments(params: dict, ctx: ToolContext) -> dict:
    code = params.get("stock_code", "")
    if not code:
        return {"error": "stock_code 不能为空"}
    from traderharness.agents.window_context import code_in_universe, universe_error

    if not code_in_universe(code, ctx):
        return universe_error(code)

    segments_data = ctx.tool_call_cache.get("_business_segments_data")
    if segments_data is None:
        return {"error": "主营业务数据未加载"}

    stock_data = segments_data[segments_data["stock_code"] == code]
    if stock_data.empty:
        return {"error": f"{code} 无主营业务数据"}

    # Filter by pub_date <= current_date
    visible = stock_data[stock_data["pub_date"] <= str(ctx.current_date)]
    if visible.empty:
        return {"error": f"{code} 在当前交易日之前无已披露的主营构成"}

    # Get the latest report period
    latest_report = visible["report_date"].max()
    latest = visible[visible["report_date"] == latest_report]
    if getattr(ctx, "tool_contract_version", None) == "v13":
        latest = latest[latest["pub_date"] == latest["pub_date"].max()]

    # Group by segment_type
    result = {
        "stock_code": code,
        "segments": [],
    }

    for _, row in latest.iterrows():
        seg = {
            "type": row.get("segment_type", ""),
            "name": row.get("segment_name", ""),
            "revenue_pct": _fmt_pct(row.get("revenue_pct")),
            "gross_margin": _fmt_pct(row.get("gross_margin")),
        }
        revenue = row.get("revenue")
        if revenue is not None and revenue == revenue:  # not NaN
            if is_current_contract(getattr(ctx, "tool_contract_version", None)):
                seg["revenue_100m_cny"] = round(float(revenue) / 1e8, 2)
            else:
                seg["revenue_billion"] = round(float(revenue) / 1e8, 2)
        result["segments"].append(seg)

    if getattr(ctx, 'tool_contract_version', None) == 'v13':
        from traderharness.data.business_segments import inspect_segments

        quality = inspect_segments(latest)
        result['segments'] = [seg for seg in result['segments'] if isinstance(seg['name'], str) and seg['name'].strip()]
        result['usable_for_direct_business_fit'] = bool(result['segments'])
        result['data_quality'] = {
            **quality,
            'next_tools': [] if quality['status'] == 'ready' else ['get_stock_info', 'get_announcement_evidence'],
            'detail': (
                '已公开的主营分部与收入占比可用。' if quality['status'] == 'ready' else
                '主营名称可用，收入占比披露不完整；可判断业务内容，不得编造精确收入贡献。'
                if quality['status'] == 'partial' else
                '当前可见记录没有可识别的主营名称，不能作为直接主营证据。'
                '同一天重复查询不会补齐；按冻结策略核验行业或公告依据，仍不足则明确记录数据阻塞。'
            ),
        }

    return result


def _fmt_pct(val) -> str | None:
    if val is None or val != val:  # NaN check
        return None
    return f"{float(val) * 100:.1f}%"


GET_BUSINESS_SEGMENTS = ToolDefinition(
    name="get_business_segments",
    description="查询股票主营业务构成（按产品/行业/地区分类的营收占比和毛利率）。数据按财报发布日期对齐，只返回当前已公开的最新报告。",
    parameters={
        "type": "object",
        "properties": {
            "stock_code": {"type": "string", "description": "股票代码，如 600519"},
        },
        "required": ["stock_code"],
    },
    handler=handle_get_business_segments,
)
