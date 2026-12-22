"""Offline tests for the dashboard (#40): its logic, its agreement with the package, and a smoke
run of the whole Streamlit app against small local files (no network)."""

import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

DASHBOARD = Path(__file__).resolve().parents[1] / "dashboard"
sys.path.insert(0, str(DASHBOARD))
import logic

from sp500_momentum import market_days, monitoring, plots


def _returns():
    months = [str(m) for m in pd.period_range("2022-11", periods=5, freq="M")]
    return pd.DataFrame(
        {
            "month_earned": months,
            "model": [0.01, -0.02, 0.03, 0.0, 0.01],
            "rule_6m": [0.02, 0.02, -0.01, 0.01, 0.0],
            "chosen_rule": [0.0, 0.05, -0.05, 0.02, 0.01],
            "spy": [0.01, 0.01, 0.01, 0.01, 0.01],
            "equal_weight": [0.0] * 5,
        }
    )


def test_palette_and_drift_reading_match_the_package():
    assert logic.SLOTS == plots.SLOTS
    for v in (0.05, 0.2, 0.4, np.nan):
        assert logic.drift_level(v) == monitoring.drift_level(v)


def test_trade_day_matches_the_package_calendar():
    """#115: the dashboard's copy of the NYSE calendar agrees with the package's on every
    calendar day from 2010 to 2035 (the package's is checked against exchange_calendars)."""
    for day in pd.date_range("2010-01-01", "2035-12-31"):
        assert logic.next_trading_day(day) == market_days.next_trading_day(day), day
    # The lists themselves too: a holiday filed under the wrong year (a Saturday 1 Jan observed
    # on the 31 Dec before) is never looked up, so the daily check alone can't see it.
    for year in range(2010, 2036):
        assert logic._market_holidays(year) == market_days.market_holidays(year), year


def test_trade_day_label_skips_holidays():
    assert logic.trade_day_label("2026-12-31") == "Monday 04 January 2027"  # 1 Jan is closed
    assert logic.trade_day_label("2026-11-30") == "Tuesday 01 December 2026"


def test_window_and_value_paths_start_at_ten_thousand():
    w = logic.window(_returns(), "2023-02")
    assert w.index.tolist() == ["2023-02", "2023-03"]
    paths = logic.value_paths(w[["spy"]])
    assert paths.index.tolist() == ["2023-01", "2023-02", "2023-03"]
    assert paths["spy"].tolist() == pytest.approx([10_000, 10_100, 10_201])


def test_summary_counts_a_first_month_loss_as_a_fall():
    s = logic.summary(pd.DataFrame({"x": [-0.1, 0.2]}))
    assert s.loc["x", "worst fall"] == pytest.approx(-0.1)
    assert s.loc["x", "$10,000 became"] == pytest.approx(10_800)


def test_live_summary_and_latest_drift():
    live = pd.DataFrame(
        {
            "decision": ["2026-11", "2026-11", "2026-12", "2026-12"],
            "strategy": ["model", "rule", "model", "rule"],
            "ret": [0.03, 0.01, -0.01, 0.02],
            "spy": [0.01, 0.01, 0.0, 0.0],
            "beat": [6, 4, 3, 7],
            "priced": [10, 10, 10, 10],
            "base_rate": [0.5, 0.5, 0.4, 0.4],
        }
    )
    s = logic.live_summary(live)
    assert s.loc["Headline model", "months"] == 2
    assert s.loc["Headline model", "picks beating SPY"] == pytest.approx(0.45)
    assert s.loc["Headline model", "average month vs SPY"] == pytest.approx(0.005)
    drift = pd.DataFrame(
        {
            "month": ["2026-09", "2026-10", "2026-10"],
            "feature": ["a", "a", "b"],
            "psi": [0.5, 0.05, 0.3],
        }
    )
    month, t = logic.latest_drift(drift, {"a": "Feature A"})
    assert month == "2026-10"
    assert t["feature"].tolist() == ["b", "Feature A"] and t["reading"].tolist() == [
        "major",
        "stable",
    ]


@pytest.fixture
def data_dir(tmp_path):
    pd.DataFrame(
        {
            "decision_date": "2026-10-30",
            "strategy": ["model", "rule"],
            "rank": [1, 1],
            "ticker": ["A", "B"],
            "price_ticker": ["A", "B"],
            "sector": ["Tech", "Energy"],
            "score": [0.01, 1.5],
            "made_at": "2026-11-05 10:00",
        }
    ).to_csv(tmp_path / "live_picks.csv", index=False)
    _returns().to_parquet(tmp_path / "strategy_returns.parquet")
    monitoring.live_record(None, pd.DataFrame(), pd.Period("2026-11", freq="M"), None).to_parquet(
        tmp_path / "live_record.parquet"
    )
    monitoring.forward_tracker(
        None, pd.DataFrame(), pd.Period("2026-11", freq="M"), None
    ).to_parquet(tmp_path / "forward_tracker.parquet")
    pd.DataFrame({"month": ["2026-10"], "feature": ["vol_3m"], "psi": [0.12]}).to_parquet(
        tmp_path / "monitoring.parquet"
    )
    meta = {
        "status": "preview",
        "updated": "2026-11-05 12:00",
        "headline": "XGBoost, by how much",
        "validation_from": "2022-11",
        "test_from": "2023-02",
        "drift_features": {"vol_3m": "Volatility (3 months)"},
        "latest_decision": "2026-10-30",
    }
    (tmp_path / "meta.json").write_text(json.dumps(meta))
    return tmp_path


def test_the_app_runs_end_to_end_offline(data_dir, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("DASHBOARD_DATA_DIR", str(data_dir))
    monkeypatch.chdir(DASHBOARD)  # the app imports its sibling module `logic`
    at = AppTest.from_file(str(DASHBOARD / "app.py"), default_timeout=60).run()
    assert not at.exception, at.exception
    assert len(at.tabs) == 5
    assert any("not investment advice" in w.value for w in at.warning)
    at.radio[0].set_value("2020–2022 (where the model was chosen)").run()
    assert not at.exception, at.exception


def _app(data_dir, monkeypatch):
    import streamlit as st
    from streamlit.testing.v1 import AppTest

    st.cache_data.clear()  # load() is cached across runs in one process: read this folder
    monkeypatch.setenv("DASHBOARD_DATA_DIR", str(data_dir))
    monkeypatch.chdir(DASHBOARD)
    return AppTest.from_file(str(DASHBOARD / "app.py"), default_timeout=60).run()


def test_the_live_tab_shows_the_forward_tracker_once_a_month_has_ended(data_dir, monkeypatch):
    pd.DataFrame(
        {
            "month": ["2026-12", "2027-01"],
            "rule": [0.10, -0.01],
            "spy": [0.10, 0.10],
            "cost": [0.001, 0.0002],
            "rule_value": [11_000.0, 10_890.0],
            "spy_value": [11_000.0, 12_100.0],
        }
    ).to_parquet(data_dir / "forward_tracker.parquet")
    at = _app(data_dir, monkeypatch)
    assert not at.exception, at.exception
    values = {m.label: m.value for m in at.metric}
    assert values == {"Chosen rule": "$10,890", "SPY": "$12,100"}


def test_the_app_still_loads_a_dataset_without_the_tracker(data_dir, monkeypatch):
    (data_dir / "forward_tracker.parquet").unlink()  # a dataset pushed before #108
    at = _app(data_dir, monkeypatch)
    assert not at.exception, at.exception
    assert len(at.tabs) == 5 and not at.metric


def test_tracker_paths_start_at_ten_thousand_the_month_before():
    tracker = pd.DataFrame(
        {
            "month": ["2026-12", "2027-01"],
            "rule_value": [11_000.0, 10_890.0],
            "spy_value": [11_000.0, 12_100.0],
        }
    )
    p = logic.tracker_paths(tracker)
    assert p.index.tolist() == ["2026-11", "2026-12", "2027-01"]
    assert p.iloc[0].tolist() == [10_000, 10_000]
    assert p.columns.tolist() == ["chosen_rule", "spy"]  # logic.LINES' names: same colours
    assert p["chosen_rule"].tolist() == [10_000, 11_000, 10_890]
    assert logic.tracker_paths(tracker.iloc[:0]).empty


def test_feature_labels_are_readable_for_whole_families():
    from sp500_momentum import plots

    assert plots.label("mkt_dji_ret_12m") == "Dow, 12-month return"
    assert plots.label("mkt_spy_ret_1m") == "SPY, last month's return"
    assert plots.label("mkt_dgs10_chg_3m") == "10-year yield, 3-month change"
    assert plots.label("month_of_year_01") == "Month: January"
    assert plots.label("sector_is_utilities") == "Sector: utilities"
    assert plots.label("dgs10") == "10-year Treasury yield"
