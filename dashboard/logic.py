"""The dashboard's calculations (#40): plain pandas, no Streamlit, tested in CI.

Deployed to the Hugging Face Space next to app.py, so it can't import the project's package (that
would install the whole model stack): the few calculations it needs live here, and the tests
check them against the package where they overlap.
"""

from functools import lru_cache

from dateutil.easter import easter  # python-dateutil comes with pandas
import numpy as np
import pandas as pd

START_DOLLARS = 10_000
# The project's validated chart palette (sp500_momentum.plots), in the same fixed order.
SLOTS = ["#2a78d6", "#eb6834", "#1baf7a"]
INK_2 = "#52514e"
LINES = {  # column -> (label, colour)
    "model": ("Headline model, top 10", SLOTS[0]),
    "rule_6m": ("Rule: 6-month top 10", SLOTS[1]),
    "chosen_rule": ("Chosen rule (top 5, 6-month, held 6)", SLOTS[2]),
    "spy": ("SPY", INK_2),
}
STRATEGY_NAMES = {"model": "Headline model", "rule": "Rule: top 6-month return"}


@lru_cache
def _market_holidays(year: int) -> frozenset[pd.Timestamp]:
    """The scheduled NYSE holidays on weekdays: a copy of `sp500_momentum.market_days`, which
    the tests check against `exchange_calendars`; a test checks this copy against it daily."""

    def observed(day):  # Sunday -> Monday; Saturday -> Friday, but not a Saturday 1 Jan
        if day.weekday() == 6:
            return day + pd.Timedelta(days=1)
        if day.weekday() == 5:
            return None if (day.month, day.day) == (1, 1) else day - pd.Timedelta(days=1)
        return day

    def nth(month, weekday, n):
        first = pd.Timestamp(year, month, 1)
        return first + pd.Timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))

    may31 = pd.Timestamp(year, 5, 31)
    fixed = [(1, 1), (7, 4), (12, 25)] + ([(6, 19)] if year >= 2022 else [])
    days = {observed(pd.Timestamp(year, m, d)) for m, d in fixed} | {
        nth(1, 0, 3),  # Martin Luther King Jr. Day
        nth(2, 0, 3),  # Washington's Birthday
        pd.Timestamp(easter(year)) - pd.Timedelta(days=2),  # Good Friday
        may31 - pd.Timedelta(days=may31.weekday()),  # Memorial Day, the last Monday of May
        nth(9, 0, 1),  # Labor Day
        nth(11, 3, 4),  # Thanksgiving
    }
    return frozenset(d for d in days if d is not None)


def next_trading_day(day) -> pd.Timestamp:
    """The first NYSE trading day after `day` (weekends and scheduled holidays skipped)."""
    day = pd.Timestamp(day).normalize() + pd.Timedelta(days=1)
    while day.weekday() >= 5 or day in _market_holidays(day.year):
        day += pd.Timedelta(days=1)
    return day


def trade_day_label(decision) -> str:
    """When picks made at `decision`'s close are bought, e.g. "Monday 04 January 2027" (#115)."""
    return next_trading_day(decision).strftime("%A %d %B %Y")


def latest_picks(live_picks: pd.DataFrame) -> tuple[str, pd.DataFrame]:
    """The most recent decision date and its picks, both strategies, in rank order."""
    latest = live_picks["decision_date"].max()
    picks = live_picks[live_picks["decision_date"] == latest].sort_values(["strategy", "rank"])
    return latest, picks


def window(returns: pd.DataFrame, start: str, end: str | None = None) -> pd.DataFrame:
    """Rows of the monthly returns (column `month_earned`, 'YYYY-MM') in [start, end]."""
    m = returns["month_earned"]
    keep = m >= start
    if end:
        keep &= m <= end
    return returns[keep].set_index("month_earned")


def value_paths(returns: pd.DataFrame, start_value: float = START_DOLLARS) -> pd.DataFrame:
    """What `start_value` grows to by the end of each month, per column, with the starting point
    as the first row (one month before the first return)."""
    if returns.empty:
        return returns
    first = (pd.Period(returns.index[0], freq="M") - 1).strftime("%Y-%m")
    grown = start_value * (1 + returns).cumprod()
    start = pd.DataFrame(
        [[start_value] * returns.shape[1]], columns=returns.columns, index=[first]
    )
    return pd.concat([start, grown])


def tracker_paths(tracker: pd.DataFrame, start_value: float = START_DOLLARS) -> pd.DataFrame:
    """The forward tracker's values (#108) by month, with the starting $10,000 as the first row
    (the month of the first tracked decision), named like `LINES` so they keep their colours."""
    if tracker.empty:
        return pd.DataFrame()
    t = tracker.set_index("month")[["rule_value", "spy_value"]]
    t.columns = ["chosen_rule", "spy"]
    first = (pd.Period(t.index[0], freq="M") - 1).strftime("%Y-%m")
    start = pd.DataFrame([[start_value, start_value]], columns=t.columns, index=[first])
    return pd.concat([start, t])


def summary(returns: pd.DataFrame) -> pd.DataFrame:
    """Per column: what $10,000 became, yearly return, volatility, worst fall, months."""
    rows = {}
    for c in returns:
        r = returns[c].dropna()
        if r.empty:
            continue
        growth = (1 + r).cumprod()
        peak = np.maximum(growth.cummax(), 1.0)
        rows[c] = {
            "$10,000 became": START_DOLLARS * growth.iloc[-1],
            "yearly return": growth.iloc[-1] ** (12 / len(r)) - 1,
            "volatility": r.std() * np.sqrt(12),
            "worst fall": float((growth / peak - 1).min()),
            "months": len(r),
        }
    return pd.DataFrame(rows).T


def live_summary(live: pd.DataFrame) -> pd.DataFrame:
    """Per strategy over all live months: months, average monthly return vs SPY, the share of
    picks that beat SPY, and the base rate (all members) over the same months."""
    if live.empty:
        return pd.DataFrame()
    g = live.assign(excess=live["ret"] - live["spy"]).groupby("strategy")
    return pd.DataFrame(
        {
            "months": g.size(),
            "average month vs SPY": g["excess"].mean(),
            "picks beating SPY": g["beat"].sum() / g["priced"].sum(),
            "base rate": g["base_rate"].mean(),
        }
    ).rename(index=STRATEGY_NAMES)


def drift_level(value: float) -> str:
    """The usual reading of a PSI value (same as sp500_momentum.monitoring.drift_level)."""
    if pd.isna(value):
        return "n/a"
    return "stable" if value < 0.1 else "moderate" if value < 0.25 else "major"


def latest_drift(monitoring: pd.DataFrame, labels: dict[str, str]) -> tuple[str, pd.DataFrame]:
    """The latest month's PSI per feature, highest first, with its reading."""
    latest = monitoring["month"].max()
    t = monitoring[monitoring["month"] == latest].copy()
    t["feature"] = t["feature"].map(lambda c: labels.get(c, c))
    t["reading"] = t["psi"].map(drift_level)
    return latest, t.sort_values("psi", ascending=False)[["feature", "psi", "reading"]]
