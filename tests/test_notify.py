"""Offline tests for the Telegram notifications (#38). No message is ever really sent."""

import datetime as dt

from hypothesis import given, settings
from hypothesis import strategies as st
from loguru import logger
import pandas as pd
import pytest
import requests

from sp500_momentum import notify as nt

TOKEN = "123456:SECRET-TOKEN"
ON = nt.Settings(token=TOKEN, channel="@channel", chat="42")


@pytest.fixture
def logs():
    lines: list[str] = []
    sink = logger.add(lambda m: lines.append(str(m)), level="DEBUG")
    yield lines
    logger.remove(sink)


class _Response:
    def __init__(self, ok=True, status=200):
        self.ok, self.status_code = ok, status


def test_send_posts_html_to_the_chat(monkeypatch):
    seen = {}

    def fake_post(url, json, timeout):
        seen.update(url=url, json=json)
        return _Response()

    monkeypatch.setattr(requests, "post", fake_post)
    assert nt.send("<b>hi</b>", "42", ON) is True
    assert seen["url"].endswith(f"bot{TOKEN}/sendMessage")
    assert seen["json"] == {
        "chat_id": "42",
        "text": "<b>hi</b>",
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }


def test_send_never_raises_and_never_logs_the_token(monkeypatch, logs):
    def boom(url, json, timeout):
        raise requests.ConnectionError(f"failed for {url}")  # the URL holds the token

    monkeypatch.setattr(requests, "post", boom)
    assert nt.send("x", "42", ON) is False
    monkeypatch.setattr(requests, "post", lambda url, json, timeout: _Response(False, 401))
    assert nt.send("x", "42", ON) is False
    text = "\n".join(logs)
    assert "ConnectionError" in text and "HTTP 401" in text
    assert TOKEN not in text


def test_unconfigured_or_dry_run_only_logs(monkeypatch, logs):
    monkeypatch.setattr(requests, "post", lambda *a, **k: pytest.fail("must not send"))
    assert nt.send("hello", "42", nt.Settings(None, None, None)) is False
    assert nt.send("hello", "42", ON, dry_run=True) is False
    assert sum("hello" in line for line in logs) == 2


def test_long_messages_are_cut_to_telegrams_limit(monkeypatch):
    sent = {}
    monkeypatch.setattr(
        requests, "post", lambda url, json, timeout: sent.update(json) or _Response()
    )
    nt.send("x" * 5000, "42", ON)
    assert len(sent["text"]) <= nt.MAX_LENGTH


def test_tradeable_means_made_before_the_next_open():
    # Stamps without a zone are the PC era's (US Central)
    assert nt.tradeable("2026-12-01 07:00", "2026-11-30")  # the PC's scheduled run
    assert not nt.tradeable("2026-11-05 10:20", "2026-10-30")  # the first, late file
    assert not nt.tradeable("2026-12-01 09:00", "2026-11-30")  # 10:00 New York: after the open


def test_tradeable_reads_utc_stamps_against_the_new_york_open():
    """#88: cloud runs stamp UTC. The open is 09:30 New York: 14:30 UTC in winter."""
    assert nt.tradeable("2026-12-01T03:17+00:00", "2026-11-30")  # the Cloudflare trigger
    assert nt.tradeable("2026-12-01T13:00+00:00", "2026-11-30")  # a late retry, still before
    assert nt.tradeable("2026-12-01T14:29+00:00", "2026-11-30")  # was wrongly "not tradeable"
    assert not nt.tradeable("2026-12-01T14:31+00:00", "2026-11-30")  # after the open


def test_tradeable_follows_daylight_saving():
    """In summer the 09:30 New York open is 13:30 UTC (EDT), not 14:30."""
    assert nt.tradeable("2026-04-01T13:29+00:00", "2026-03-31")
    assert not nt.tradeable("2026-04-01T13:31+00:00", "2026-03-31")
    # A Central stamp in summer: 08:29 CDT is 09:29 New York, just before the open
    assert nt.tradeable("2026-04-01 08:29", "2026-03-31")
    assert not nt.tradeable("2026-04-01 08:31", "2026-03-31")


def test_tradeable_skips_new_years_day():
    """#109: after the 31 Dec 2026 decision the market next opens Mon 4 Jan 2027, 09:30 EST
    (14:30 UTC, 08:30 Central). 1 Jan is a holiday, so a late retry that day is still in time."""
    assert nt.tradeable("2027-01-01T03:17+00:00", "2026-12-31")  # the Worker's run
    assert nt.tradeable("2027-01-01T20:00+00:00", "2026-12-31")  # a late backup run
    assert nt.tradeable("2027-01-04T14:29+00:00", "2026-12-31")
    assert not nt.tradeable("2027-01-04T15:00+00:00", "2026-12-31")
    assert nt.tradeable("2027-01-04 08:29", "2026-12-31")  # a zoneless (Central) stamp
    assert not nt.tradeable("2027-01-04 08:31", "2026-12-31")


def test_tradeable_skips_labor_day():
    """Fri 31 Aug 2029 -> Labor Day (Mon 3 Sep) -> open Tue 4 Sep, 09:30 EDT = 13:30 UTC."""
    assert nt.tradeable("2029-09-03T15:00+00:00", "2029-08-31")
    assert nt.tradeable("2029-09-04T13:29+00:00", "2029-08-31")
    assert not nt.tradeable("2029-09-04T13:31+00:00", "2029-08-31")


def _reference_tradeable(made_at: pd.Timestamp, decision: pd.Timestamp) -> bool:
    """A plain reference: walk forward day by day to the first weekday that isn't on the
    holiday list, and compare with 09:30 New York built with the standard library's zoneinfo."""
    from zoneinfo import ZoneInfo

    from sp500_momentum import market_days

    day = decision.date() + dt.timedelta(days=1)
    while day.weekday() >= 5 or pd.Timestamp(day) in market_days.market_holidays(day.year):
        day += dt.timedelta(days=1)
    open_at = dt.datetime.combine(day, dt.time(9, 30), tzinfo=ZoneInfo("America/New_York"))
    return made_at.to_pydatetime() < open_at


@settings(max_examples=300, deadline=None)
@given(
    decision=st.dates(dt.date(2010, 1, 1), dt.date(2035, 12, 31)).filter(
        lambda d: d.weekday() < 5
    ),
    minutes=st.integers(0, 10 * 24 * 60),
)
def test_tradeable_matches_a_simple_reference(decision, minutes):
    """Any decision weekday and any stamp up to ten days after it (UTC)."""
    decision = pd.Timestamp(decision)
    made = decision.tz_localize("UTC") + pd.Timedelta(minutes=minutes)
    assert nt.tradeable(made.isoformat(), str(decision.date())) == _reference_tradeable(
        made, decision
    )


def test_the_monthly_run_stamps_made_at_in_utc_with_its_zone():
    from sp500_momentum.modeling import predict

    stamp = predict.stamp_now()
    assert stamp.endswith("+00:00") and pd.Timestamp(stamp).tzinfo is not None
    assert nt.tradeable(stamp, "2099-12-30")  # made now, long before that trade day's open


def _record(made_at="2026-12-01 07:00"):
    return pd.DataFrame(
        {
            "decision_date": "2026-11-30",
            "strategy": ["model", "model", "rule"],
            "ticker": ["A", "B", "C"],
            "price_ticker": ["A", "B", "C"],
            "made_at": made_at,
        }
    )


def _prices():
    rows = []
    for t, entry, close in [("A", 10, 12), ("B", 10, 9), ("C", 20, 21), ("SPY", 100, 102)]:
        rows += [
            {"price_ticker": t, "month": "2026-11", "entry_px": entry, "close_adj": entry},
            {"price_ticker": t, "month": "2026-12", "entry_px": None, "close_adj": close},
        ]
    return pd.DataFrame(rows)


def test_live_result_scores_last_months_picks_once_the_month_is_over():
    r = nt.live_result(_record(), _prices(), pd.Period("2027-01", freq="M")).set_index("strategy")
    assert r.loc["model", "ret"] == pytest.approx((0.2 - 0.1) / 2)
    assert r.loc["model", "spy"] == pytest.approx(0.02)
    assert r.loc["model", "beat"] == 1 and r.loc["rule", "beat"] == 1
    # December not over yet, or picks made too late: nothing to report
    assert nt.live_result(_record(), _prices(), pd.Period("2026-12", freq="M")) is None
    late = _record(made_at="2026-12-05 10:00")
    assert nt.live_result(late, _prices(), pd.Period("2027-01", freq="M")) is None


def test_picks_message_has_both_lists_the_result_and_the_footer():
    picks = pd.DataFrame({"strategy": ["model", "rule"], "ticker": ["AT&T", "B"], "rank": [1, 1]})
    result = pd.DataFrame(
        [
            {
                "strategy": "model",
                "decision": "2026-11",
                "ret": 0.05,
                "spy": 0.02,
                "beat": 6,
                "priced": 10,
            }
        ]
    )
    msg = nt.picks_message(picks, pd.Timestamp("2026-11-30"), result, (["NEW"], ["OLD"]), 0.99)
    assert "AT&amp;T" in msg  # escaped for Telegram's HTML
    assert "Buy at the next open (Tue 01 Dec 2026)" in msg
    assert "+5.0% vs SPY +2.0%; 6 of 10 beat SPY" in msg
    assert "+1 (NEW), −1 (OLD)" in msg
    assert msg.endswith(nt.FOOTER)


def test_picks_message_names_the_real_next_open():
    """#115: after the 31 Dec 2026 decision the market opens Mon 4 Jan 2027 (1 Jan is closed)."""
    picks = pd.DataFrame({"strategy": ["model", "rule"], "ticker": ["A", "B"], "rank": [1, 1]})
    msg = nt.picks_message(picks, pd.Timestamp("2026-12-31"), None, ([], []), 0.99)
    assert "Buy at the next open (Mon 04 Jan 2027)" in msg
    assert "$10,000" not in msg  # no tracker passed: no tracker line


def test_picks_message_shows_the_forward_tracker_once_a_month_has_ended():
    picks = pd.DataFrame({"strategy": ["model", "rule"], "ticker": ["A", "B"], "rank": [1, 1]})
    tracker = pd.DataFrame(
        {
            "month": ["2026-12", "2027-01"],
            "rule_value": [11_000.0, 10_875.4],
            "spy_value": [11_000.0, 12_100.0],
        }
    )
    args = (picks, pd.Timestamp("2027-01-29"), None, ([], []), 0.99)
    msg = nt.picks_message(*args, tracker=tracker)
    assert "<b>$10,000 from the start of December 2026 to the end of January 2027</b>" in msg
    assert "Chosen rule (the rule list's first 5, each held 6 months): $10,875" in msg
    assert "SPY: $12,100" in msg
    # before the first month ends the table is empty: the message says nothing about it
    assert "$10,000" not in nt.picks_message(*args, tracker=tracker.iloc[:0])


def test_alert_and_av_messages():
    assert "no sector for KVUE" in nt.alert_message("Monthly run", ["no sector for KVUE"])
    msg = nt.av_message({"ok": 20, "reused_ticker": 3}, 146, 0, False)
    assert msg == "Alpha Vantage pull: 23 tried (ok 20, reused_ticker 3). 146 left."
    assert "queue is empty" in nt.av_message({}, 0, 0, False)


def test_chats_from_updates_lists_private_chats_and_channels():
    updates = {
        "result": [
            {"message": {"chat": {"id": 42, "type": "private", "first_name": "Me"}}},
            {"channel_post": {"chat": {"id": -100123, "type": "channel", "title": "Picks"}}},
            {"message": {"chat": {"id": 42, "type": "private", "first_name": "Me"}}},
        ]
    }
    assert nt.chats_from_updates(updates) == [
        {"id": 42, "type": "private", "name": "Me"},
        {"id": -100123, "type": "channel", "name": "Picks"},
    ]


def test_index_changes_in_the_window():
    changes = pd.DataFrame(
        {
            "date": ["2026-10-15", "2026-11-10", "2026-12-02"],
            "added_ticker": ["X", "Y", "Z"],
            "removed_ticker": ["P", None, "R"],
        }
    )
    assert nt.index_changes(changes, "2026-10-30", "2026-11-30") == (["Y"], [])
