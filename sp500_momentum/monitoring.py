"""Model monitoring and the small tables behind the live dashboard (#40).

- **Input drift:** the Population Stability Index (PSI) of a feature, one month against the
  training years. Bins are the reference's deciles; PSI = sum((cur - ref) * ln(cur / ref)) over
  bins. The usual reading: under 0.1 stable, 0.1-0.25 moderate shift, over 0.25 a major shift
  (the model is being asked about a market unlike the one it learned from).
- **The live record:** every tradeable month of live picks whose holding month has ended: each
  strategy's average return from the next open to the following month-end close, SPY's over the
  same span, and how many picks beat it.
- **The forward tracker (#108):** $10,000 in the rule chosen on 2010-22 against $10,000 in SPY,
  from the first live picks made before their trade, valued at each month-end close.
- **Strategy returns:** the monthly net returns of the strategies the dashboard draws, from the
  same simulation as notebook 04.
"""

from loguru import logger
import numpy as np
import pandas as pd

from sp500_momentum import backtest as bt
from sp500_momentum.config import (
    COST_PER_SIDE,
    HOLD_MONTHS,
    RULE_CHECK_FROM,
    SPLIT,
    START_DOLLARS,
    TRACKER_HOLD,
    TRACKER_SIGNAL,
    TRACKER_START,
    TRACKER_TOP_N,
)

EPS = 1e-4  # floor for an empty bin's share, so the log stays finite


# ---------------------------------------------------------------------------------------------
# Drift
# ---------------------------------------------------------------------------------------------


def psi(reference: pd.Series, current: pd.Series, bins: int = 10) -> float:
    """Population Stability Index of `current` against `reference` (blanks ignored)."""
    ref, cur = reference.dropna().to_numpy(), current.dropna().to_numpy()
    if len(ref) < bins or len(cur) == 0:
        return float("nan")
    edges = np.unique(np.quantile(ref, np.linspace(0, 1, bins + 1)))
    if len(edges) < 3:  # (almost) constant reference: no meaningful bins
        return float("nan")
    edges[0], edges[-1] = -np.inf, np.inf
    r = np.histogram(ref, edges)[0] / len(ref)
    c = np.histogram(cur, edges)[0] / len(cur)
    r, c = np.maximum(r, EPS), np.maximum(c, EPS)
    return float(np.sum((c - r) * np.log(c / r)))


def drift_table(
    features: pd.DataFrame,
    columns: list[str],
    ref: tuple[str, str] = (SPLIT["train"][0], SPLIT["validation"][1]),
    since: str = RULE_CHECK_FROM,
) -> pd.DataFrame:
    """PSI of each column, each decision month from `since`, against the decisions in `ref`
    (the training years, 2010-22 by default). Long format: month, feature, psi."""
    d = pd.to_datetime(features["date"])
    reference = features[(d >= ref[0]) & (d <= ref[1])]
    later = features[d >= since]
    rows = []
    for date, g in later.groupby("date"):
        for col in columns:
            rows.append(
                {
                    "month": pd.Timestamp(date).strftime("%Y-%m"),
                    "feature": col,
                    "psi": psi(reference[col], g[col]),
                }
            )
    return pd.DataFrame(rows)


def drift_level(value: float) -> str:
    """The usual reading of a PSI value."""
    if pd.isna(value):
        return "n/a"
    return "stable" if value < 0.1 else "moderate" if value < 0.25 else "major"


# ---------------------------------------------------------------------------------------------
# The live record
# ---------------------------------------------------------------------------------------------


def live_record(
    record: pd.DataFrame | None,
    prices: pd.DataFrame,
    asof: pd.Period,
    tradeable,
    members: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """One row per (decision month, strategy) whose holding month has ended before `asof`, for
    picks made before their trade (`tradeable(made_at, decision_date)`). With `members` (date,
    price_ticker of every member at each decision), `base_rate` is the share of all members that
    beat SPY over the same span: what a random pick would score."""
    cols = ["decision", "strategy", "ret", "spy", "beat", "priced", "picks", "base_rate"]
    if record is None or record.empty:
        return pd.DataFrame(columns=cols)
    ok = record[[tradeable(m, d) for m, d in zip(record["made_at"], record["decision_date"])]]
    if ok.empty:
        return pd.DataFrame(columns=cols)
    months = pd.PeriodIndex(pd.to_datetime(ok["decision_date"]), freq="M")
    p = prices.assign(month=pd.PeriodIndex(prices["month"], freq="M")).set_index(
        ["price_ticker", "month"]
    )

    def ret(ticker: str, m: pd.Period) -> float:
        try:
            return p.loc[(ticker, m + 1), "close_adj"] / p.loc[(ticker, m), "entry_px"] - 1
        except KeyError:
            return float("nan")

    member_months = (
        None
        if members is None
        else members.assign(m=pd.PeriodIndex(pd.to_datetime(members["date"]), freq="M"))
    )
    rows = []
    for m in sorted(set(months[months + 1 < asof])):
        spy = ret("SPY", m)
        base = float("nan")
        if member_months is not None:
            everyone = pd.Series(
                [ret(t, m) for t in member_months.loc[member_months["m"] == m, "price_ticker"]]
            ).dropna()
            base = float((everyone > spy).mean()) if len(everyone) else float("nan")
        for s, g in ok[months == m].groupby("strategy"):
            r = pd.Series([ret(t, m) for t in g["price_ticker"]])
            rows.append(
                {
                    "decision": str(m),
                    "strategy": s,
                    "ret": r.mean(),
                    "spy": spy,
                    "beat": int((r > spy).sum()),
                    "priced": int(r.notna().sum()),
                    "picks": len(g),
                    "base_rate": base,
                }
            )
    return pd.DataFrame(rows, columns=cols)


# ---------------------------------------------------------------------------------------------
# The forward tracker (#108)
# ---------------------------------------------------------------------------------------------

TRACKER_COLUMNS = ["month", "rule", "spy", "cost", "rule_value", "spy_value"]


def tracker_rule() -> str:
    """The grid's name for the tracked rule, to compare with the grid's own choice."""
    return f"{bt.rule_name(TRACKER_SIGNAL, TRACKER_TOP_N)}_h{TRACKER_HOLD}"


def close_and_open(prices: pd.DataFrame, last: pd.Period) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Month x price_ticker tables of the month-end close and of the open after it, up to
    `last` (or the end of the data, if sooner: a missing month is never filled in). A series'
    last month has no next open, so its close is used, and after that both stay flat (cash),
    as in `backtest.value_matrix`."""
    p = prices.assign(month=pd.PeriodIndex(prices["month"], freq="M"))
    p = p[p["month"] <= last].assign(
        open_px=lambda d: pd.to_numeric(d["entry_px"], errors="coerce").fillna(d["close_adj"])
    )
    tables = [
        p.pivot_table(index="month", columns="price_ticker", values=v, aggfunc="last")
        for v in ["close_adj", "open_px"]
    ]
    months = pd.period_range(tables[0].index.min(), tables[0].index.max(), freq="M")
    close, entry = (t.reindex(months).ffill() for t in tables)
    return close, entry.reindex(columns=close.columns)


def forward_tracker(
    record: pd.DataFrame | None,
    prices: pd.DataFrame,
    asof: pd.Period,
    tradeable,
    start: str = TRACKER_START,
    top_n: int = TRACKER_TOP_N,
    hold: int = TRACKER_HOLD,
    cost: float = COST_PER_SIDE,
    start_value: float = START_DOLLARS,
) -> pd.DataFrame:
    """$`start_value` in the chosen rule against $`start_value` in SPY, from the first tracked
    decision on (decisions.md, 11 Dec 2026). One row per finished month earned (before `asof`):
    each side's return, the rule's cost, and what each `start_value` has become.

    The rule's picks are the first `top_n` of the recorded rule list at each decision from
    `start`, made before their trade (`tradeable(made_at, decision_date)`), held `hold` months
    in staggered slots and valued at month-end closes (`backtest.simulate_at_close`). SPY is
    bought at the same first open and held (no cost: its fee is in its price)."""
    empty = pd.DataFrame(columns=TRACKER_COLUMNS)
    if record is None or record.empty:
        return empty
    r = record[(record["strategy"] == "rule") & (record["rank"] <= top_n)]
    made_in_time = [bool(tradeable(m, d)) for m, d in zip(r["made_at"], r["decision_date"])]
    r = r.loc[np.array(made_in_time, dtype=bool)]  # an empty list would select columns
    months = pd.PeriodIndex(pd.to_datetime(r["decision_date"]), freq="M")
    last = asof - 1  # the last finished month
    keep = (months >= pd.Period(start, freq="M")) & (months < last)
    r, months = r[keep], months[keep]
    if r.empty:
        return empty
    picks = {
        m: g.sort_values("rank")["price_ticker"].tolist() for m, g in r.groupby(months, sort=True)
    }
    close, entry = close_and_open(prices, last)
    sim = bt.simulate_at_close(picks, close, entry, hold, cost)
    first = min(picks)
    spy = pd.Series(
        {
            e: close.loc[e, "SPY"]
            / (entry.loc[first, "SPY"] if e == first + 1 else close.loc[e - 1, "SPY"])
            - 1
            for e in sim.index
        }
    )
    out = pd.DataFrame(
        {
            "month": sim.index.astype(str),
            "rule": sim["ret"].to_numpy(),
            "spy": spy.to_numpy(),
            "cost": sim["cost"].to_numpy(),
        }
    )
    out["rule_value"] = start_value * (1 + out["rule"]).cumprod()
    out["spy_value"] = start_value * (1 + out["spy"]).cumprod()
    return out[TRACKER_COLUMNS]


# ---------------------------------------------------------------------------------------------
# Strategy returns for the dashboard's paths
# ---------------------------------------------------------------------------------------------


def strategy_returns(
    panel: pd.DataFrame,
    prices: pd.DataFrame,
    scores: pd.DataFrame,
    headline: str,
    rf: pd.Series,
) -> pd.DataFrame:
    """Monthly net returns (by month earned) of the strategies the dashboard draws: the headline
    model and the 6-month rule at top 10 (1-month hold, equal weight), the rule chosen on
    2010-22 (by Sharpe net of `rf`, the Fed Funds rate, exactly as in notebook 04), SPY and the
    all-members basket. Same simulation as notebook 04."""
    values = bt.value_matrix(prices)
    bench = bt.benchmark_returns(panel, values)
    out = {}
    for name, col in [("model", headline), ("rule_6m", "ret_6m")]:
        src = bt.merge_scores(panel, scores, [headline]) if name == "model" else panel
        picks = bt.buffered_picks(bt.ranked(src, col), 10, keep=10)
        out[name] = bt.simulate(picks, values, hold=1)["ret"]
    grid_panel = bt.add_rule_preds(panel)
    grid_r, grid_c = bt.run_grid(grid_panel, values, HOLD_MONTHS)
    best, _, _ = bt.selection_check(grid_r, bench, rf, grid_c, RULE_CHECK_FROM)
    if best != tracker_rule():  # only a change to the 2010-22 data could do this
        logger.warning(
            f"The grid now chooses {best}, but the forward tracker follows {tracker_rule()} "
            "(frozen in config, #108): check what changed in the data"
        )
    out["chosen_rule"] = grid_r[best]
    out["spy"] = bench["spy"]
    out["equal_weight"] = bench["equal_weight"]
    rets = pd.DataFrame(out)
    rets.index = rets.index.astype(str)
    rets.index.name = "month_earned"
    return rets.reset_index()
