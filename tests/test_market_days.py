"""The NYSE trading-day calendar (#109), checked against an independent library.

`exchange_calendars` is a test-only oracle: the monthly run never imports it. Our own list is
compared with it year by year, so a misunderstanding of a holiday rule can't pass both the code
and its tests.
"""

from pathlib import Path
import re

import exchange_calendars as xc
import pandas as pd
import pytest

from sp500_momentum import market_days as md
from sp500_momentum.modeling import predict as pr

YEARS = range(2010, 2036)
XNYS = xc.get_calendar("XNYS", start="2010-01-01", end="2036-12-31")


def test_holidays_match_the_exchange_calendar_every_year():
    """Every scheduled NYSE holiday from 2010 to 2035, observance rules included."""
    for year in YEARS:
        theirs = {
            d
            for d in XNYS.regular_holidays.holidays(f"{year}-01-01", f"{year}-12-31")
            if d.weekday() < 5
        }
        assert md.market_holidays(year) == theirs, year


@pytest.mark.parametrize(
    ("day", "closed"),
    [
        ("2027-01-01", True),  # New Year's Day, a Friday
        ("2023-01-02", True),  # 1 Jan 2023 was a Sunday: observed on the Monday
        ("2021-12-31", False),  # 1 Jan 2022 was a Saturday: no Friday observance at year end
        ("2026-07-03", True),  # 4 Jul 2026 is a Saturday: observed on the Friday
        ("2021-06-18", False),  # Juneteenth began in 2022
        ("2022-06-20", True),  # 19 Jun 2022 was a Sunday: observed on the Monday
        ("2029-09-03", True),  # Labor Day
    ],
)
def test_observance_rules(day, closed):
    day = pd.Timestamp(day)
    assert (day in md.market_holidays(day.year)) is closed


def test_next_trading_day_after_every_month_end_matches_the_exchange():
    """The trade day after each decision (the month's last trading day), 2010-2035."""
    for month in pd.period_range("2010-01", "2035-12", freq="M"):
        decision = pr.last_trading_day(month)
        assert decision == XNYS.date_to_session(decision, direction="previous"), month
        assert md.next_trading_day(decision) == XNYS.next_session(decision), month


@pytest.mark.parametrize(
    ("decision", "trade_day"),
    [
        ("2026-12-31", "2027-01-04"),  # New Year's Day on a Friday
        ("2029-08-31", "2029-09-04"),  # Labor Day after a Friday month-end
        ("2027-05-28", "2027-06-01"),  # Memorial Day on 31 May
        ("2026-11-30", "2026-12-01"),  # an ordinary month
        ("2026-10-30", "2026-11-02"),  # a weekend only
    ],
)
def test_next_trading_day_examples(decision, trade_day):
    assert md.next_trading_day(pd.Timestamp(decision)) == pd.Timestamp(trade_day)


def test_no_weekday_only_business_day_offsets_are_left():
    """#115: `BDay` skips weekends but not holidays, so "decision + BDay(1)" once showed a closed
    day as the next open. Trading days come from the calendar only, in the package and the
    dashboard."""
    root = Path(__file__).resolve().parents[1]
    offenders = [
        f"{path.relative_to(root)}:{n}"
        for folder in ("sp500_momentum", "dashboard")
        for path in sorted((root / folder).rglob("*.py"))
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if re.search(r"\b(BDay|BusinessDay)\b", line)
    ]
    assert offenders == []
