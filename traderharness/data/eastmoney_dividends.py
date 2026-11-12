"""Batch implemented dividends; current plans are not historical version archives."""

from __future__ import annotations

import json
import math
import re
from datetime import timedelta

import httpx
import pandas as pd

from traderharness.data.disclosure_checkpoints import DisclosureJournal
from traderharness.data.network import RequestPolicy, SharedRequestGate, resilient_request
from traderharness.data.update_providers import DIVIDEND_COLUMNS

URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
REPORT = "RPT_SHAREBONUS_DET"
QUERY_FIELDS = ("NOTICE_DATE", "EX_DIVIDEND_DATE")


def _stamp(value):
    result = pd.to_datetime(value, errors="coerce")
    if pd.isna(result):
        raise ValueError("分红缺少有效的公告、登记或除权日期")
    return pd.Timestamp(result)


def _hs_security(item):
    code, security = str(item.get("SECURITY_CODE", "")), str(item.get("SECUCODE", ""))
    return bool(re.fullmatch(r"(?:6\d{5}\.SH|(?:00|30)\d{4}\.SZ)", security)) and security[:6] == code


def parse_sharebonus(item):
    """Reject unclear plans; expose the final plan only after its latest notice.

    Upstream ratio and pretax cash fields are per ten shares, corroborated by
    IMPL_PLAN_PROFILE. Do not multiply them by ten as for BaoStock per-share data.
    """
    if not _hs_security(item) or item.get("ASSIGN_PROGRESS") != "实施分配":
        raise ValueError("分红仅接收沪深 A 股/CDR 的实施分配方案")
    notice = _stamp(item.get("NOTICE_DATE"))
    available = notice + pd.Timedelta(days=1) if notice == notice.normalize() else notice.ceil("D")
    record, ex = (_stamp(item.get(k)).normalize() for k in ("EQUITY_RECORD_DATE", "EX_DIVIDEND_DATE"))
    period = _stamp(item.get("REPORT_DATE")).normalize()
    plan = _stamp(item.get("PLAN_NOTICE_DATE"))
    if record >= ex or available > ex or plan > notice or period > ex:
        raise ValueError("分红时序不明确或当前更正晚于除权，不能回填历史执行日")
    profile = str(item.get("IMPL_PLAN_PROFILE", "")).strip()
    if not re.match(r"^10(?:\D|$)", profile):
        raise ValueError("分红方案未明确每 10 股口径")
    values = {}
    for key, token in (("BONUS_RATIO", r"送"), ("IT_RATIO", r"转(?:增)?"), ("PRETAX_BONUS_RMB", r"派")):
        match = re.search(token + r"\s*(\d+(?:\.\d+)?)", profile)
        described = float(match[1]) if match else 0.0
        raw = item.get(key)
        # A missing component is zero only when the explicit implemented plan
        # also lacks that component. Never convert a malformed numeric to zero.
        if raw is None and not match:
            number = 0.0
        else:
            number = float(raw) if raw is not None else float("nan")
        if not math.isfinite(number) or number < 0 or abs(number - described) > 0.000001:
            raise ValueError(f"分红字段 {key} 与每 10 股实施方案不一致")
        values[key] = number
    total = item.get("BONUS_IT_RATIO")
    if total is not None and (
        not math.isfinite(float(total)) or abs(float(total) - values["BONUS_RATIO"] - values["IT_RATIO"]) > 0.000001
    ):
        raise ValueError("分红送转总比例与分项不一致")
    if not any(values.values()):
        raise ValueError("实施分配方案没有明确正数现金或股份")
    code = str(item["SECURITY_CODE"])
    return dict(
        stock_code=code,
        ann_date=available.normalize(),
        bonus_shares=values["BONUS_RATIO"],
        transfer_shares=values["IT_RATIO"],
        cash_dividend=values["PRETAX_BONUS_RMB"],
        ex_date=ex,
        record_date=record,
        progress="实施",
        report_date=period,
        raw_latest_notice_date=notice,
        raw_plan_notice_date=plan,
        available_at=available,
        source="eastmoney_sharebonus",
        source_url=f"https://data.eastmoney.com/yjfp/detail/{code}.html",
        implementation_profile=profile,
        unit="per_ten_shares",
        time_precision="conservative_date",
    )


class EastmoneyDividendsProvider:
    supports_bulk_disclosures = True

    def __init__(self, *, interval=1.0, page_size=500, max_pages=5000):
        if not 1 <= page_size <= 500:
            raise ValueError("page_size must be between 1 and 500")
        self.page_size, self.max_pages = page_size, max_pages
        self.request_gate = SharedRequestGate("eastmoney", interval, scope="dividends")
        self.last_failed = []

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
            "dividends",
            "eastmoney_sharebonus",
            start,
            end,
            root=checkpoint_root,
            resume_key=f"{resume_key}:{self.page_size}:v1" if resume_key else None,
            max_pages=self.max_pages,
            checkpoint=checkpoint,
            progress=progress,
        )
        journal.receipt.update(
            source_scope="current_implemented_dividend_index",
            markets=["SH", "SZ"],
            securities_selected=list(codes),
            unit="per_ten_shares",
            timestamp_rule="latest_notice_date + 1 day",
            limitation="当前实施方案索引；不提供被覆盖的历史修订版本，不用于恢复早期预案。",
        )
        selected, unique, frames, queries = set(codes), {}, [], []
        rejected = [
            dict(stock_code=str(code), reason="当前已验证分红合同仅支持沪深 A 股和存托凭证")
            for code in codes
            if not re.fullmatch(r"(?:6\d{5}|(?:00|30)\d{4})", str(code))
        ]
        self.last_failed = []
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
                        sortColumns="NOTICE_DATE,SECURITY_CODE,REPORT_DATE,EX_DIVIDEND_DATE",
                        sortTypes="-1,-1,-1,-1",
                        source="WEB",
                        client="WEB",
                        filter=f"(ASSIGN_PROGRESS=\"实施分配\")({field}>='{lower}')({field}<'{upper}')",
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
                                raise ValueError("东方财富分红分页无效：" + str(message))
                        total, pages, items = int(data["count"]), int(data["pages"]), data["data"]
                        if total < 0 or pages != (total + self.page_size - 1) // self.page_size:
                            raise ValueError("东方财富分红总页数不一致")
                        if expected_total is not None and (total, pages) != (expected_total, expected_pages):
                            raise ValueError("东方财富分红总数在分页中变化")
                        expected_total, expected_pages = total, pages
                        if not isinstance(items, list) or len(items) != min(
                            self.page_size, max(0, total - (page - 1) * self.page_size)
                        ):
                            raise ValueError("东方财富分红分页提前结束或缺行")
                        records = []
                        for item in items:
                            if not lower <= _stamp(item.get(field)).date() < upper:
                                raise ValueError("东方财富分红返回查询日期外的数据")
                            identity = (
                                str(item.get("SECUCODE")),
                                str(item.get("REPORT_DATE")),
                                str(item.get("EX_DIVIDEND_DATE")),
                            )
                            if identity in seen:
                                raise ValueError("东方财富分红分页重复事件")
                            seen.add(identity)
                            encoded = json.dumps(item, sort_keys=True, ensure_ascii=False)
                            if identity in unique:
                                if unique[identity] != encoded:
                                    raise ValueError("东方财富分红在索引查询期间发生变动，请重新创建任务")
                                continue
                            unique[identity] = encoded
                            code = str(item.get("SECURITY_CODE", ""))
                            if not _hs_security(item) or (selected and code not in selected):
                                continue
                            try:
                                row = parse_sharebonus(item)
                            except (ValueError, TypeError) as error:
                                rejected.append(
                                    dict(
                                        stock_code=code,
                                        report_date=str(item.get("REPORT_DATE")),
                                        ex_date=str(item.get("EX_DIVIDEND_DATE")),
                                        reason=str(error),
                                    )
                                )
                                continue
                            if start <= row["ann_date"].date() <= end or start <= row["ex_date"].date() <= end:
                                records.append(row)
                        return pd.DataFrame(records) if records else pd.DataFrame(columns=DIVIDEND_COLUMNS)

                    _, frame = journal.page(
                        [REPORT, params], lambda: self._page(params, client=client, deadline=deadline), normalize
                    )
                    frames.append(frame)
                    if page >= expected_pages:
                        break
                    page += 1
                if len(seen) != expected_total:
                    raise ValueError("东方财富分红去重条数和总数不符")
                queries.append(dict(field=field, raw_records=expected_total, pages=expected_pages))
        self.last_failed = sorted({r["stock_code"] for r in rejected})
        journal.receipt.update(
            queries=queries, unique_source_records=len(unique), quality_complete=not rejected, rejected_records=rejected
        )
        result = journal.finish(frames)
        result.attrs["query_receipt"] = result.attrs.pop("collection_receipt")
        return result
