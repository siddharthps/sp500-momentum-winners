"""Offline tests for drift and the live record (#40)."""

from hypothesis import given, settings
from hypothesis import strategies as st
import numpy as np
import pandas as pd
import pytest

from sp500_momentum import monitoring as mon


def test_psi_is_zero_for_the_same_distribution_and_grows_with_a_shift():
    rng = np.random.default_rng(0)
    ref = pd.Series(rng.normal(0, 1, 5000))
    assert mon.psi(ref, ref) == pytest.approx(0.0, abs=1e-9)
    small = mon.psi(ref, pd.Series(rng.normal(0.1, 1, 2000)))
    big = mon.psi(ref, pd.Series(rng.normal(1.5, 1, 2000)))
    assert small < 0.1  # a small shift reads as stable
    assert big > 0.25  # a large one as a major shift
    assert np.isnan(mon.psi(pd.Series([1.0] * 100), ref))  # constant reference: no bins
    assert [mon.drift_level(v) for v in (0.05, 0.2, 0.4, np.nan)] == [
        "stable",
        "moderate",
        "major",
        "n/a",
    ]


def test_drift_table_compares_each_month_with_the_reference_years():
    dates = pd.to_datetime(["2015-01-30"] * 50 + ["2023-01-31"] * 50 + ["2023-02-28"] * 50)
    rng = np.random.default_rng(1)
    x = np.concatenate([rng.normal(0, 1, 50), rng.normal(0, 1, 50), rng.normal(3, 1, 50)])
    f = pd.DataFrame({"date": dates, "x": x})
    t = mon.drift_table(f, ["x"], ref=("2010-01-01", "2022-12-31"), since="2023-01-01")
    assert t["month"].tolist() == ["2023-01", "2023-02"]
    assert t["psi"].iloc[1] > 0.25 > t["psi"].iloc[0]


def test_live_record_with_a_base_rate():
    record = pd.DataFrame(
        {
            "decision_date": "2026-11-30",
            "strategy": ["model", "model"],
            "ticker": ["A", "B"],
            "price_ticker": ["A", "B"],
            "made_at": "2026-12-01 07:00",
        }
    )
    rows = []
    for t, entry, close in [("A", 10, 12), ("B", 10, 9), ("C", 10, 10.1), ("SPY", 100, 102)]:
        rows += [
            {"price_ticker": t, "month": "2026-11", "entry_px": entry, "close_adj": entry},
            {"price_ticker": t, "month": "2026-12", "entry_px": None, "close_adj": close},
        ]
    prices = pd.DataFrame(rows)
    members = pd.DataFrame({"date": pd.Timestamp("2026-11-30"), "price_ticker": ["A", "B", "C"]})
    table = mon.live_record(
        record, prices, pd.Period("2027-01", freq="M"), lambda m, d: True, members
    )
    r = table.iloc[0]
    assert (r["decision"], r["beat"], r["priced"]) == ("2026-11", 1, 2)
    assert r["base_rate"] == pytest.approx(1 / 3)  # only A of A, B, C beat SPY's +2%
    empty = mon.live_record(None, prices, pd.Period("2027-01", freq="M"), lambda m, d: True)
    assert empty.empty and "base_rate" in empty.columns


# --- The forward tracker (#108) --------------------------------------------------------------

# Month-end closes; the next open equals the close, so the numbers can be worked by hand.
_CLOSES = {
    "SPY": {"2026-11": 100, "2026-12": 110, "2027-01": 121, "2027-02": 999},
    "A": {"2026-10": 10, "2026-11": 10, "2026-12": 12, "2027-01": 12, "2027-02": 99},
    "B": {"2026-11": 10, "2026-12": 10, "2027-01": 15, "2027-02": 99},
    "C": {"2026-10": 10, "2026-11": 10, "2026-12": 100, "2027-01": 100, "2027-02": 99},
    "D": {"2026-12": 20, "2027-01": 10, "2027-02": 99},
}
JAN, FEB = pd.Period("2027-01", freq="M"), pd.Period("2027-02", freq="M")


def _prices(closes=_CLOSES) -> pd.DataFrame:
    rows = [
        {"price_ticker": t, "month": m, "close_adj": c, "entry_px": c}
        for t, by_month in closes.items()
        for m, c in by_month.items()
    ]
    return pd.DataFrame(rows)


def _picks(decision: str, strategy: str, tickers: list[str], made_at: str) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "decision_date": decision,
            "strategy": strategy,
            "rank": range(1, len(tickers) + 1),
            "ticker": tickers,
            "price_ticker": tickers,
            "made_at": made_at,
        }
    )


def _record(nov_made_at: str = "2026-12-01T03:17+00:00") -> pd.DataFrame:
    return pd.concat(
        [
            _picks("2026-10-30", "rule", ["C", "C"], "2026-11-05T15:00+00:00"),  # made late
            _picks("2026-11-30", "rule", ["A", "B", "C"], nov_made_at),  # C is rank 3
            _picks("2026-11-30", "model", ["C"], nov_made_at),
            _picks("2026-12-31", "rule", ["D", "A"], "2027-01-01T03:17+00:00"),
        ],
        ignore_index=True,
    )


def _before_the_open(made_at: str, decision: str) -> bool:
    return made_at < f"{(pd.Timestamp(decision) + pd.offsets.BDay(1)):%Y-%m-%d}T14:30"


def _track(record, closes=_CLOSES, asof=FEB, **kw) -> pd.DataFrame:
    kw = {"start": "2026-11", "top_n": 2, "hold": 2, "cost": 0.0} | kw
    return mon.forward_tracker(record, _prices(closes), asof, _before_the_open, **kw)


def test_forward_tracker_follows_the_rules_top_n_against_spy_from_the_start():
    t = _track(_record())
    # Dec: A +20%, B flat -> +10%. Jan: the Nov slot holds A 12/22 (flat), B 10/22 (+50%);
    # the new slot D -50%, A flat -> -25%; the month is the average of the two slots.
    # Feb hasn't ended (asof), the Oct picks were made after their trade, C is rank 3 of 2,
    # and the model's picks aren't the rule's.
    assert t["month"].tolist() == ["2026-12", "2027-01"]
    jan = ((10 / 22) * 0.5 - 0.25) / 2
    assert t["rule"].tolist() == pytest.approx([0.10, jan])
    assert t["spy"].tolist() == pytest.approx([0.10, 0.10])
    assert t["rule_value"].tolist() == pytest.approx([11_000, 11_000 * (1 + jan)])
    assert t["spy_value"].tolist() == pytest.approx([11_000, 12_100])


def test_forward_tracker_skips_picks_made_after_their_trade_and_keeps_the_due_slot():
    late = _track(_record(nov_made_at="2026-12-01T15:00+00:00"))
    # The Nov picks were made after the 1 Dec open: the first counted decision is December.
    assert late["month"].tolist() == ["2027-01"]
    assert late["rule"].tolist() == pytest.approx([-0.25])
    no_dec = _track(_record()[lambda r: r["decision_date"] != "2026-12-31"])
    # No December picks (a missed month): the Nov slot is held on and the empty slot waits.
    assert no_dec["rule"].tolist() == pytest.approx([0.10, (10 / 22) * 0.5])


def test_forward_tracker_is_empty_before_the_first_month_ends():
    assert _track(_record(), asof=pd.Period("2026-12", freq="M")).empty
    empty = _track(None)
    assert empty.empty and {"month", "rule_value", "spy_value"} <= set(empty.columns)


def test_forward_tracker_defaults_are_the_chosen_rule():
    from sp500_momentum.config import LIVE_TOP_N, TRACKER_HOLD, TRACKER_TOP_N

    # the chosen rule's picks are read from the live rule list, so that list must be long enough
    assert (TRACKER_TOP_N, TRACKER_HOLD) == (5, 6) and TRACKER_TOP_N <= LIVE_TOP_N
    assert mon.tracker_rule() == "pred_mom_6m_top5_h6"  # the grid's name for the book's rule
    only_model = _record()[lambda r: r["strategy"] == "model"]
    assert _track(only_model).empty  # no rule rows at all: empty, not an error


_MONTHS = [str(pd.Period("2026-11", freq="M") + i) for i in range(5)]
_price = st.floats(min_value=1, max_value=100, allow_nan=False, allow_infinity=False)


@settings(max_examples=100, deadline=None)
@given(
    base=st.lists(_price, min_size=len(_MONTHS) * 10, max_size=len(_MONTHS) * 10),
    noise=st.lists(_price, min_size=len(_MONTHS) * 10, max_size=len(_MONTHS) * 10),
    t=st.integers(min_value=0, max_value=len(_MONTHS) - 1),
)
def test_forward_tracker_never_looks_ahead(base, noise, t):
    """Changing any price after month t (closes after t, and the opens that follow t's close)
    leaves every value up to t unchanged."""

    def prices(vals) -> pd.DataFrame:
        it = iter(vals)
        return pd.DataFrame(
            [
                {"price_ticker": tk, "month": m, "close_adj": next(it), "entry_px": next(it)}
                for tk in ["SPY", "A", "B", "C", "D"]
                for m in _MONTHS
            ]
        )

    cut = _MONTHS[t]
    changed = prices(base)
    later = prices(noise)
    changed.loc[changed["month"] > cut, "close_adj"] = later["close_adj"]
    changed.loc[changed["month"] >= cut, "entry_px"] = later["entry_px"]
    record = pd.concat(
        [
            _picks("2026-11-30", "rule", ["A", "B"], "2026-12-01T03:17+00:00"),
            _picks("2026-12-31", "rule", ["C", "D"], "2027-01-01T03:17+00:00"),
            _picks("2027-01-29", "rule", ["A", "D"], "2027-02-01T03:17+00:00"),
        ],
        ignore_index=True,
    )
    asof = pd.Period(_MONTHS[-1], freq="M") + 1
    kw = {"start": "2026-11", "top_n": 2, "hold": 2, "cost": 0.001}
    a = mon.forward_tracker(record, prices(base), asof, _before_the_open, **kw)
    b = mon.forward_tracker(record, changed, asof, _before_the_open, **kw)
    upto = lambda df: df[df["month"] <= cut].reset_index(drop=True)
    pd.testing.assert_frame_equal(upto(a), upto(b))
