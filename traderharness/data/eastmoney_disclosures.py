"""Independent announcement transport with explicit historical PIT boundaries."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pandas as pd

from traderharness.data.disclosure_checkpoints import DisclosureJournal
from traderharness.data.errors import CancelledError
from traderharness.data.network import (
    ProviderBlockedError,
    ProviderCircuitOpenError,
    RequestPolicy,
    SharedRequestGate,
    resilient_request,
)
from traderharness.data.stock_registry_loader import is_a_share_stock_code

URL = "https://np-anotice-stock.eastmoney.com/api/security/ann"


def _public_time(value):
    try:
        # Upstream uses a colon before milliseconds, not an ISO decimal point.
        return pd.Timestamp(datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S:%f"))
    except ValueError:
        parsed = pd.to_datetime(value, errors="coerce")
        if pd.isna(parsed) or " " not in str(value):
            raise ValueError("东方财富公告缺少可验证的公开时间，不能按名义日期回填历史。") from None
        return parsed


class EastmoneyAnnouncementsProvider:
    requires_collection_receipt = True

    def __init__(self, *, interval=1.0, padding_days=7, max_pages=5000):
        self.request_gate = SharedRequestGate("eastmoney", interval, scope="disclosure")
        self.padding_days = padding_days
        self.max_pages = max_pages

    def fetch(
        self, start, end, *, checkpoint_root=None, resume_key=None, checkpoint=None, progress=None, max_pages=None
    ):
        lower, upper = start - timedelta(days=self.padding_days), end + timedelta(days=self.padding_days)
        journal = DisclosureJournal(
            "announcements",
            "eastmoney",
            start,
            end,
            root=checkpoint_root,
            resume_key=f"{resume_key}:{self.padding_days}" if resume_key else None,
            max_pages=self.max_pages if max_pages is None else max_pages,
            checkpoint=checkpoint,
            progress=progress,
        )
        journal.receipt.update(
            source_scope="nominal_date_window",
            query_start_date=str(lower),
            query_end_date=str(upper),
            timestamp_rule="max(display_time,eiTime)",
            limitation="按名义公告日扩展查询并按实际公开时间筛选；不证明发布时间区间已穷尽。",
        )
        frames, seen, expected_total, page = [], set(), None, 1
        with httpx.Client(
            timeout=20, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"}
        ) as client:
            while True:

                def fetch():
                    params = dict(
                        sr="-1",
                        page_size="100",
                        page_index=str(page),
                        ann_type="A",
                        client_source="web",
                        f_node="0",
                        s_node="0",
                        begin_time=str(lower),
                        end_time=str(upper),
                    )
                    return resilient_request(
                        client, "GET", URL, params=params, gate=self.request_gate, policy=RequestPolicy(max_attempts=2)
                    ).json()

                def normalize(payload):
                    nonlocal expected_total
                    data = payload.get("data") if isinstance(payload, dict) else None
                    if not isinstance(data, dict) or "total_hits" not in data or not isinstance(data.get("list"), list):
                        raise ValueError("东方财富公告分页结构无效。")
                    total, items = int(data["total_hits"]), data["list"]
                    if total < 0 or (expected_total is not None and total != expected_total):
                        raise ValueError("东方财富公告总数变化，不能混用分页快照。")
                    expected_total = total
                    if len(items) != min(100, max(0, total - (page - 1) * 100)):
                        raise ValueError("东方财富公告分页提前结束或缺行。")
                    records = []
                    for item in items:
                        identifier = str(item.get("art_code", ""))
                        if not identifier or identifier in seen:
                            raise ValueError("东方财富公告缺少标识或分页重复。")
                        seen.add(identifier)
                        notice_date = pd.to_datetime(item.get("notice_date"), errors="coerce")
                        if pd.isna(notice_date) or not lower <= notice_date.date() <= upper:
                            raise ValueError("东方财富返回所选名义公告区间外的数据。")
                        displayed, indexed = _public_time(item.get("display_time")), _public_time(item.get("eiTime"))
                        available = max(displayed, indexed)
                        if not start <= available.date() <= end:
                            continue
                        for security in item.get("codes", []):
                            code = str(security.get("stock_code", ""))
                            if not is_a_share_stock_code(code):
                                continue
                            records.append(
                                dict(
                                    stock_code=code,
                                    stock_name=security.get("short_name", ""),
                                    title=item.get("title", ""),
                                    announcement_time=available,
                                    available_at=available,
                                    time_precision="timestamp",
                                    display_time=displayed,
                                    eiTime=indexed,
                                    notice_date=notice_date,
                                    source="eastmoney",
                                    source_id=identifier,
                                    announcement_source="eastmoney",
                                    announcement_id=identifier,
                                    source_url=f"https://data.eastmoney.com/notices/detail/{code}/{identifier}.html",
                                    pdf_url="",
                                    ann_type=",".join(x.get("column_name", "") for x in item.get("columns", [])),
                                )
                            )
                    return pd.DataFrame(records)

                _, frame = journal.page([str(lower), str(upper), page], fetch, normalize)
                frames.append(frame)
                if page * 100 >= expected_total:
                    break
                page += 1
        if len(seen) != expected_total:
            raise ValueError("东方财富公告总数与去重条数不一致。")
        return journal.finish(frames)

    @staticmethod
    def partial(start, end, *, checkpoint_root=None, error, **options):
        from traderharness.data.disclosure_checkpoints import find_disclosure_partial
        from traderharness.paths import dataset_dir

        root = Path(checkpoint_root) if checkpoint_root is not None else dataset_dir()
        return find_disclosure_partial(root, 'eastmoney', start, end, error=error)


class CascadingAnnouncementsProvider:
    requires_collection_receipt = True

    def __init__(self, primary=None, fallback=None):
        from traderharness.data.update_providers import CninfoAnnouncementsProvider

        self.primary = primary if primary is not None else CninfoAnnouncementsProvider()
        self.fallback = fallback if fallback is not None else EastmoneyAnnouncementsProvider()

    def fetch(self, start, end, **options):
        try:
            return self.primary.fetch(start, end, **options)
        except (httpx.HTTPError, ProviderBlockedError, ProviderCircuitOpenError, TimeoutError, ValueError) as exc:
            # A complete HTTP response can still have invalid pagination. Its
            # failed evidence must remain failed, but an independent publisher
            # can supply usable announcements under its own narrower receipt.
            original = dict(source="cninfo", type=type(exc).__name__, message=str(exc))
            progress = options.get("progress") or (lambda **kw: None)
            progress(supplier="东方财富公告备用", fallback_reason=str(exc), primary_error=original)
            try:
                frame = self.fallback.fetch(start, end, **options)
            except CancelledError:
                raise
            except Exception as backup_error:
                frame = None
                for provider, failed in [(self.fallback, backup_error), (self.primary, exc)]:
                    partial = getattr(provider, 'partial', None)
                    if callable(partial):
                        try:
                            frame = partial(start, end, error=str(failed), **options)
                            break
                        except (OSError, ValueError, KeyError, TypeError):
                            continue
                if frame is None:
                    raise backup_error from exc
                frame.attrs['collection_receipt']['fallback_error'] = dict(
                    source='eastmoney', type=type(backup_error).__name__, message=str(backup_error))
            if "collection_receipt" in frame.attrs:
                frame.attrs["collection_receipt"]["fallback_reason"] = str(exc)
                frame.attrs["collection_receipt"]["primary_error"] = original
            return frame
