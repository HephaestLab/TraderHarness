"""Conservative corporate-action writes: identical aliases never execute twice."""

from __future__ import annotations

import pandas as pd

from traderharness.data.dividend_events import action_date, action_terms, same_action_terms
from traderharness.data.writers import TableWriter, WriteResult


class DividendsWriter(TableWriter):
    """Keep original visible rows; quarantine economic revisions as conflicts.

    Canonical currently has no version-aware corporate-action consumer. Rejecting
    conflicting terms is safer than overwriting history or executing two versions.
    The caller retains rejected raw/staging evidence and exposes last_report.
    """

    def __init__(self, path):
        super().__init__(path, ["stock_code", "ann_date", "ex_date", "report_date"])
        self.last_report = {"duplicates_ignored": 0, "conflicts": []}

    _date = staticmethod(action_date)
    _terms = staticmethod(action_terms)

    def merge(self, delta):
        self.last_report = {"duplicates_ignored": 0, "conflicts": []}
        existing = pd.read_parquet(self.path) if self.path.exists() else pd.DataFrame()
        if delta.empty:
            return WriteResult(len(existing), len(existing))
        if {"stock_code", "ann_date", "ex_date", "record_date"} - set(delta):
            raise ValueError("分红行动缺少证券或关键日期")
        receipt = delta.attrs.get("query_receipt", {})
        if not existing.empty:
            delta = self._align_delta_schema(existing, delta)
        rows = existing.to_dict("records")
        incoming = delta.to_dict("records")
        # Report period is essential: two periods can legitimately pay on the
        # same ex-date, even with identical terms.
        index = {}
        for i, row in enumerate(rows):
            day = self._date(row.get("ex_date"))
            if day:
                index.setdefault((str(row["stock_code"]), day), []).append(i)

        def verified_period(row, matches):
            """Only a complete ex-date query can identify an unknown old row."""
            day = self._date(row["ex_date"])
            if not (
                receipt.get("complete") is True
                and receipt.get("quality_complete") is True
                and receipt.get("source") == "eastmoney_sharebonus"
                and receipt.get("start_date", "~") <= day <= receipt.get("end_date", "")
                and any(q.get("field") == "EX_DIVIDEND_DATE" for q in receipt.get("queries", []))
                and row.get("source") == "eastmoney_sharebonus"
                and len(matches) == 1
            ):
                return False
            candidates = {
                self._date(item.get("report_date"))
                for item in incoming
                if str(item["stock_code"]) == str(row["stock_code"])
                and self._date(item["ex_date"]) == day
                and same_action_terms(item, rows[matches[0]])
            }
            return candidates == {self._date(row.get("report_date"))} and None not in candidates

        for row in incoming:
            code, day = str(row["stock_code"]), self._date(row["ex_date"])
            announced = self._date(row["ann_date"])
            if not announced or (day and announced > day):
                raise ValueError("分红实施公告晚于行动日期或缺失，不能回填历史")
            if not day:
                rows.append(row)
                continue
            self._terms(row)
            period = self._date(row.get("report_date"))
            all_matches = index.get((code, day), [])
            matches = [i for i in all_matches if self._date(rows[i].get("report_date")) == period]
            unknown = [i for i in all_matches if not self._date(rows[i].get("report_date"))]
            if period and unknown:
                if verified_period(row, all_matches) and same_action_terms(rows[unknown[0]], row):
                    rows[unknown[0]]["report_date"] = row["report_date"]
                    matches = unknown
                else:
                    self.last_report["conflicts"].append(
                        {"stock_code": code, "ex_date": day, "reason": "旧记录缺少报告期，无法证明与新行动的对应关系"}
                    )
                    continue
            elif not period and all_matches:
                self.last_report["conflicts"].append(
                    {"stock_code": code, "ex_date": day, "reason": "分红身份不明：缺少报告期，不能按相同金额合并"}
                )
                continue
            if matches:
                if any(not same_action_terms(rows[i], row) for i in matches):
                    self.last_report["conflicts"].append(
                        {"stock_code": code, "ex_date": day, "reason": "同一行动的现金、送转或登记日冲突"}
                    )
                    continue
                self.last_report["duplicates_ignored"] += 1
                # Preserve legacy ann_date rather than claiming it was verified.
                # Attach the independently verified implementation availability.
                if row.get("source") in {"eastmoney_sharebonus", "baostock_dividends"}:
                    for i in matches:
                        prior = self._date(rows[i].get("implemented_available_at"))
                        rows[i]["implemented_available_at"] = max(filter(None, [prior, announced]))
                continue
            if row.get("source") in {"eastmoney_sharebonus", "baostock_dividends"}:
                row["implemented_available_at"] = announced
            index.setdefault((code, day), []).append(len(rows))
            rows.append(row)
        if self.last_report["conflicts"]:
            first = self.last_report["conflicts"][0]
            raise ValueError(f"分红行动冲突：{first['stock_code']} {first['ex_date']}；保留旧数据，需核验更正证据")
        combined = pd.DataFrame(rows)
        if "report_date" not in combined:
            combined["report_date"] = None
        # Do not deduplicate unknown legacy identities as a side effect of an
        # unrelated merge. Equal economics may belong to different periods.
        combined = combined.reset_index(drop=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        combined.to_parquet(temporary, index=False, compression="zstd")
        temporary.replace(self.path)
        return WriteResult(len(existing), len(combined))
