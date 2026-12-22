"""NYSE trading days (#109): the scheduled holidays, and the next trading day after a date.

One calendar for the whole project: the monthly run's last trading day of a month, and the trade
day `notify.tradeable` checks the picks' timing against. Only scheduled holidays are listed. An
unscheduled closure (a national day of mourning, say) is missing, which can only make
`tradeable` stricter (an earlier assumed open), never admit late picks. The tests compare the list
with the `exchange_calendars` library for every year from 2010.
"""

from functools import lru_cache

from dateutil.easter import easter
import pandas as pd

JUNETEENTH_FROM = 2022  # first observed by the NYSE in 2022


def _observed(day: pd.Timestamp) -> pd.Timestamp | None:
    """NYSE observance of a fixed-date holiday: Sunday moves to Monday, Saturday to Friday,
    except that a Saturday New Year's Day isn't observed on the 31 Dec before (NYSE Rule 7.2)."""
    if day.weekday() == 6:
        return day + pd.Timedelta(days=1)
    if day.weekday() == 5:
        return None if (day.month, day.day) == (1, 1) else day - pd.Timedelta(days=1)
    return day


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> pd.Timestamp:
    """The n-th given weekday (Monday = 0) of a month."""
    first = pd.Timestamp(year, month, 1)
    return first + pd.Timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> pd.Timestamp:
    """The last given weekday (Monday = 0) of a month."""
    end = pd.Timestamp(year, month, 1) + pd.offsets.MonthEnd(0)
    return end - pd.Timedelta(days=(end.weekday() - weekday) % 7)


@lru_cache
def market_holidays(year: int) -> frozenset[pd.Timestamp]:
    """The weekdays of `year` on which the NYSE is closed for a scheduled holiday."""
    fixed = [(1, 1), (7, 4), (12, 25)] + ([(6, 19)] if year >= JUNETEENTH_FROM else [])
    days = {_observed(pd.Timestamp(year, month, day)) for month, day in fixed}
    days |= {
        _nth_weekday(year, 1, 0, 3),  # Martin Luther King Jr. Day
        _nth_weekday(year, 2, 0, 3),  # Washington's Birthday
        pd.Timestamp(easter(year)) - pd.Timedelta(days=2),  # Good Friday
        _last_weekday(year, 5, 0),  # Memorial Day
        _nth_weekday(year, 9, 0, 1),  # Labor Day
        _nth_weekday(year, 11, 3, 4),  # Thanksgiving
    }
    return frozenset(d for d in days if d is not None)


def is_trading_day(day: pd.Timestamp) -> bool:
    """A weekday that isn't a scheduled NYSE holiday."""
    day = pd.Timestamp(day).normalize()
    return day.weekday() < 5 and day not in market_holidays(day.year)


def next_trading_day(day: pd.Timestamp) -> pd.Timestamp:
    """The first trading day after `day` (midnight, no zone)."""
    day = pd.Timestamp(day).normalize() + pd.Timedelta(days=1)
    while not is_trading_day(day):
        day += pd.Timedelta(days=1)
    return day
