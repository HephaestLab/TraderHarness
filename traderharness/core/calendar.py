"""TradingCalendar — Chinese A-share trading calendar with holidays."""

from __future__ import annotations

from datetime import date, timedelta

# Chinese market holidays and government compensation workdays.
# The second set contains weekend make-up office workdays. Chinese stock
# exchanges remain closed on those weekends, so both sets are market closures.
# Format: year -> (holiday closures, weekend make-up closures)
_CALENDAR_DATA: dict[int, tuple[set[date], set[date]]] = {
    # SSE annual notices [2020] 48 and [2021] 37. Only weekday closures
    # need listing: weekend make-up workdays are excluded by weekday below.
    # https://www.sse.com.cn/disclosure/announcement/general/c/c_20201224_5286949.shtml
    # https://www.sse.com.cn/disclosure/announcement/general/c/c_20211220_5662606.shtml
    2021: (
        {
            date(2021, 1, 1),
            *(date(2021, 2, d) for d in (11, 12, 15, 16, 17)),
            date(2021, 4, 5),
            *(date(2021, 5, d) for d in (3, 4, 5)),
            date(2021, 6, 14),
            date(2021, 9, 20), date(2021, 9, 21),
            *(date(2021, 10, d) for d in (1, 4, 5, 6, 7)),
        },
        set(),
    ),
    2022: (
        {
            date(2022, 1, 3), date(2022, 1, 31),
            *(date(2022, 2, d) for d in (1, 2, 3, 4)),
            date(2022, 4, 4), date(2022, 4, 5),
            *(date(2022, 5, d) for d in (2, 3, 4)),
            date(2022, 6, 3), date(2022, 9, 12),
            *(date(2022, 10, d) for d in (3, 4, 5, 6, 7)),
        },
        set(),
    ),
    2023: (
        {
            # 元旦
            date(2023, 1, 2),
            # 春节
            date(2023, 1, 23),
            date(2023, 1, 24),
            date(2023, 1, 25),
            date(2023, 1, 26),
            date(2023, 1, 27),
            # 清明
            date(2023, 4, 5),
            # 劳动节
            date(2023, 5, 1),
            date(2023, 5, 2),
            date(2023, 5, 3),
            # 端午
            date(2023, 6, 22),
            date(2023, 6, 23),
            # 中秋+国庆
            date(2023, 9, 29),
            date(2023, 10, 2),
            date(2023, 10, 3),
            date(2023, 10, 4),
            date(2023, 10, 5),
            date(2023, 10, 6),
        },
        {
            date(2023, 1, 28),
            date(2023, 1, 29),  # 春节调休
            date(2023, 4, 23),
            date(2023, 5, 6),  # 劳动节调休
            date(2023, 6, 25),  # 端午调休
            date(2023, 10, 7),
            date(2023, 10, 8),  # 国庆调休
        },
    ),
    2024: (
        {
            # 元旦
            date(2024, 1, 1),
            # 春节
            date(2024, 2, 9),
            date(2024, 2, 12),
            date(2024, 2, 13),
            date(2024, 2, 14),
            date(2024, 2, 15),
            date(2024, 2, 16),
            # 清明
            date(2024, 4, 4),
            date(2024, 4, 5),
            # 劳动节
            date(2024, 5, 1),
            date(2024, 5, 2),
            date(2024, 5, 3),
            # 端午
            date(2024, 6, 10),
            # 中秋
            date(2024, 9, 16),
            date(2024, 9, 17),
            # 国庆
            date(2024, 10, 1),
            date(2024, 10, 2),
            date(2024, 10, 3),
            date(2024, 10, 4),
            date(2024, 10, 7),
        },
        {
            date(2024, 2, 4),
            date(2024, 2, 18),  # 春节调休
            date(2024, 4, 7),  # 清明调休
            date(2024, 4, 28),
            date(2024, 5, 11),  # 劳动节调休
            date(2024, 9, 14),  # 中秋调休
            date(2024, 9, 29),
            date(2024, 10, 12),  # 国庆调休
        },
    ),
    2025: (
        {
            # 元旦
            date(2025, 1, 1),
            # 春节
            date(2025, 1, 28),
            date(2025, 1, 29),
            date(2025, 1, 30),
            date(2025, 1, 31),
            date(2025, 2, 3),
            date(2025, 2, 4),
            # 清明
            date(2025, 4, 4),
            # 劳动节
            date(2025, 5, 1),
            date(2025, 5, 2),
            date(2025, 5, 5),
            # SSE notice [2025] No. 22: May 31–June 2 closed; May 30 open.
            # https://www.sse.com.cn/disclosure/announcement/general/c/c_20250522_10779724.shtml
            date(2025, 6, 2),
            # 中秋+国庆
            date(2025, 10, 1),
            date(2025, 10, 2),
            date(2025, 10, 3),
            date(2025, 10, 6),
            date(2025, 10, 7),
            date(2025, 10, 8),
        },
        {
            date(2025, 1, 26),
            date(2025, 2, 8),  # 春节调休
            date(2025, 4, 27),  # 劳动节调休
            date(2025, 9, 28),
            date(2025, 10, 11),  # 国庆调休
        },
    ),
    # Shanghai Stock Exchange notice [2025] No. 45, published 2025-12-22.
    # Weekend dates are already excluded by weekday checks; they are included
    # in the second set where the notice explicitly names make-up workdays.
    2026: (
        {
            date(2026, 1, 1),
            date(2026, 1, 2),
            date(2026, 2, 16),
            date(2026, 2, 17),
            date(2026, 2, 18),
            date(2026, 2, 19),
            date(2026, 2, 20),
            date(2026, 2, 23),
            date(2026, 4, 6),
            date(2026, 5, 1),
            date(2026, 5, 4),
            date(2026, 5, 5),
            date(2026, 6, 19),
            date(2026, 9, 25),
            date(2026, 10, 1),
            date(2026, 10, 2),
            date(2026, 10, 5),
            date(2026, 10, 6),
            date(2026, 10, 7),
        },
        {
            date(2026, 1, 4),
            date(2026, 2, 14),
            date(2026, 2, 28),
            date(2026, 5, 9),
            date(2026, 9, 20),
            date(2026, 10, 10),
        },
    ),
}


class TradingCalendar:
    """Chinese A-share trading calendar.

    A day is a trading day only when it is a weekday (Mon-Fri) and not an
    exchange holiday. Government weekend make-up workdays remain closed.
    """

    def __init__(self, *, strict: bool = False) -> None:
        self.strict = strict
        self._holidays: set[date] = set()
        for _year, (holidays, weekend_closures) in _CALENDAR_DATA.items():
            self._holidays.update(holidays)
            self._holidays.update(weekend_closures)

    def is_trading_day(self, d: date) -> bool:
        if self.strict and d.year not in _CALENDAR_DATA:
            raise ValueError(
                f"No authoritative exchange calendar is bundled for {d.year}; "
                "update TraderHarness before running or downloading that year."
            )
        if d in self._holidays:
            return False
        return d.weekday() < 5

    def get_trading_days(self, start: date, end: date) -> list[date]:
        days = []
        current = start
        while current <= end:
            if self.is_trading_day(current):
                days.append(current)
            current += timedelta(days=1)
        return days

    def next_trading_day(self, d: date) -> date:
        current = d + timedelta(days=1)
        while not self.is_trading_day(current):
            current += timedelta(days=1)
        return current

    def prev_trading_day(self, d: date) -> date:
        current = d - timedelta(days=1)
        while not self.is_trading_day(current):
            current -= timedelta(days=1)
        return current

    def trading_days_between(self, start: date, end: date) -> int:
        return len(self.get_trading_days(start, end))
