"""Bulk Eastmoney financial summaries with explicit field and revision semantics."""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pandas as pd

from traderharness.data.disclosure_checkpoints import DisclosureJournal
from traderharness.data.network import RequestPolicy, SharedRequestGate, resilient_request

URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
REPORT = "RPT_LICO_FN_CPD"
QUERY_FIELDS = ("NOTICE_DATE", "UPDATE_DATE", "EITIME")
MARKET_FILTER = '(SECURITY_TYPE_CODE in ("058001001","058001008"))(TRADE_MARKET_CODE!="069001017")'


def _timestamp(value):
    stamp = pd.to_datetime(value, errors="coerce")
    if pd.isna(stamp):
        raise ValueError("东方财富财报缺少有效公告/修订时间，不能回填历史")
    return pd.Timestamp(stamp)


def parse_cpd(item):
    """Keep parent profit, total operating revenue and basic EPS distinctly named.

    Percentage fields arrive as percent, money fields as CNY. A midnight date
    provides day precision only; conservatively expose it on the following day.
    The legacy pub_date consumer uses calendar dates, so ceil intraday availability.
    """
    notice, updated = (_timestamp(item.get(key)) for key in ("NOTICE_DATE", "UPDATE_DATE"))
    indexed = _timestamp(item.get("EITIME"))
    available = max(
        stamp + pd.Timedelta(days=1) if stamp == stamp.normalize() else stamp for stamp in (notice, updated, indexed)
    )
    period = _timestamp(item.get("REPORTDATE"))
    if period > available:
        raise ValueError("东方财富财报统计期晚于可用日期")

    def number(key, scale=1.0):
        value = pd.to_numeric(item.get(key), errors="coerce")
        if pd.isna(value):
            return None
        if not float("-inf") < float(value) < float("inf"):
            raise ValueError(f"东方财富财报含非有限数值 {key}")
        return float(value) * scale

    # CPD does not provide consolidated profit, main-business revenue or TTM EPS.
    # Keeping these null is intentional, never an alias of a different measure.
    return dict(
        stock_code=str(item["SECURITY_CODE"]),
        stat_date=period.normalize(),
        pub_date=available.ceil("D"),
        available_at=available,
        raw_notice_date=notice,
        source_update_date=updated,
        source_indexed_at=indexed,
        source="eastmoney_cpd",
        time_precision="conservative_date",
        roe_basis="weighted_average",
        currency="CNY",
        source_url=f"https://data.eastmoney.com/bbsj/{period.strftime('%Y%m')}/yjbb.html",
        roe=number("WEIGHTAVG_ROE", 0.01),
        gross_margin=number("XSMLL", 0.01),
        net_profit_margin=None,
        net_profit=None,
        eps_ttm=None,
        revenue=None,
        yoy_equity=None,
        yoy_asset=None,
        yoy_net_profit=None,
        yoy_eps=None,
        yoy_pni=number("SJLTZ", 0.01),
        parent_net_profit=number("PARENT_NETPROFIT"),
        total_operating_revenue=number("TOTAL_OPERATE_INCOME"),
        basic_eps=number("BASIC_EPS"),
        yoy_total_operating_revenue=number("YSTZ", 0.01),
    )


class EastmoneyFundamentalsProvider:
    """Traverse three publication/revision indexes once for the requested universe.

    Do not invoke this provider per security batch. The query receipt certifies
    the current summary index, not a complete archive of historical revisions.
    """

    supports_bulk_disclosures = True

    def __init__(self, *, interval=1.0, page_size=500, max_pages=5000):
        if not 1 <= page_size <= 500:
            raise ValueError("page_size must be between 1 and 500")
        self.page_size, self.max_pages = page_size, max_pages
        self.request_gate = SharedRequestGate("eastmoney", interval, scope="fundamentals")

    def _page(self, params, *, client, deadline=None):
        return resilient_request(
            client,
            "GET",
            URL,
            params=params,
            gate=self.request_gate,
            policy=RequestPolicy(max_attempts=2),
            deadline=deadline,
        ).json()

    def fetch(
        self, codes, start, end, *, checkpoint_root=None, resume_key=None, checkpoint=None, progress=None, deadline=None
    ):
        lower, upper = start - timedelta(days=1), end + timedelta(days=1)
        journal = DisclosureJournal(
            "fundamentals_summary",
            "eastmoney_cpd",
            start,
            end,
            root=checkpoint_root,
            resume_key=f"{resume_key}:{self.page_size}:v1" if resume_key else None,
            max_pages=self.max_pages,
            checkpoint=checkpoint,
            progress=progress,
        )
        journal.receipt.update(
            source_scope="current_financial_summary_index",
            timestamp_rule="ceil(max(date_end,update_end,EITIME))",
            limitation="当前财报摘要的公告/修订索引；不包含被覆盖的历史修订版本。沪深A股和存托凭证。",
            securities_selected=list(codes),
            monetary_unit="CNY",
            ratio_unit="fraction",
        )
        selected = set(codes)
        unique, frames, queries = {}, [], []
        with httpx.Client(
            timeout=20, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"}
        ) as client:
            for field in QUERY_FIELDS:
                expected_total, expected_pages, seen, page = None, None, set(), 1
                while True:
                    params = dict(
                        reportName=REPORT,
                        columns="ALL",
                        pageSize=str(self.page_size),
                        pageNumber=str(page),
                        sortColumns="UPDATE_DATE,SECURITY_CODE,REPORTDATE",
                        sortTypes="-1,-1,-1",
                        filter=f"{MARKET_FILTER}({field}>='{lower}')({field}<'{upper}')",
                    )

                    def normalize(payload):
                        nonlocal expected_total, expected_pages
                        data = payload.get("result") if isinstance(payload, dict) else None
                        if not isinstance(data, dict) or payload.get("success") is not True:
                            if (
                                isinstance(payload, dict)
                                and payload.get("code") == 9201
                                and payload.get("message") == "返回数据为空"
                            ):
                                data = dict(count=0, pages=0, data=[])
                            else:
                                message = (
                                    payload.get("message", "未知响应") if isinstance(payload, dict) else "未知响应"
                                )
                                raise ValueError("东方财富财报分页无效：" + str(message))
                        total, pages, items = int(data["count"]), int(data["pages"]), data["data"]
                        if total < 0 or pages != (total + self.page_size - 1) // self.page_size:
                            raise ValueError("东方财富财报总页数不一致")
                        if expected_total is not None and (total, pages) != (expected_total, expected_pages):
                            raise ValueError("东方财富财报总数在分页中变化")
                        expected_total, expected_pages = total, pages
                        if not isinstance(items, list) or len(items) != min(
                            self.page_size, max(0, total - (page - 1) * self.page_size)
                        ):
                            raise ValueError("东方财富财报分页提前结束或缺行")
                        records = []
                        for item in items:
                            if not lower <= _timestamp(item.get(field)).date() < upper:
                                raise ValueError("东方财富财报返回查询日期外的数据")
                            code, security = str(item.get("SECURITY_CODE", "")), str(item.get("SECUCODE", ""))
                            if len(code) != 6 or not code.isdigit() or not security.endswith((".SH", ".SZ")):
                                raise ValueError("东方财富财报返回沪深证券范围之外的数据")
                            identity = (security, str(item.get("REPORTDATE")))
                            if identity in seen:
                                raise ValueError("东方财富财报分页重复证券报表")
                            seen.add(identity)
                            encoded = json.dumps(item, sort_keys=True, ensure_ascii=False)
                            if identity in unique:
                                if unique[identity] != encoded:
                                    raise ValueError("东方财富财报在索引查询期间发生修订，请重新创建任务")
                                continue
                            unique[identity] = encoded
                            row = parse_cpd(item)
                            if (not selected or code in selected) and start <= row["pub_date"].date() <= end:
                                records.append(row)
                        return pd.DataFrame(records)

                    _, frame = journal.page(
                        [REPORT, params], lambda: self._page(params, client=client, deadline=deadline), normalize
                    )
                    frames.append(frame)
                    if page >= expected_pages:
                        break
                    page += 1
                if len(seen) != expected_total:
                    raise ValueError("东方财富财报去重条数和总数不符")
                queries.append(dict(field=field, raw_records=expected_total, pages=expected_pages))
        journal.receipt.update(queries=queries, unique_source_records=len(unique))
        result = journal.finish(frames)
        result.attrs["query_receipt"] = result.attrs.pop("collection_receipt")
        return result
