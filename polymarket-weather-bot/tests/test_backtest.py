"""Backtest building blocks: no-hindsight rules, data parsing, and a synthetic replay."""
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np

from wxbot.backtest import (
    BacktestResult,
    DecisionRecord,
    best_blend_weight,
    brier,
    lead_days_needed,
    parse_previous_runs,
    price_at,
    simulate_event,
)
from wxbot.config import Config
from wxbot.forecast import ForecastSet, Series
from wxbot.metar import local_day_bounds, parse_metar_text
from wxbot.rules import Bucket, EventSpec, MarketSpec

TZ = ZoneInfo("America/New_York")


def test_lead_days_never_uses_a_run_published_after_the_decision():
    day = date(2026, 12, 10)
    _, end = local_day_bounds(day, TZ)
    for offset, hour in ((-1, 18), (0, 8), (0, 12), (0, 15), (-2, 23), (0, 23)):
        t = datetime.combine(day + timedelta(days=offset), datetime.min.time(), TZ).replace(hour=hour).astimezone(UTC)
        n = lead_days_needed(t, end)

        def public_by_t(k):  # newest run allowed for the day's last hour (start <= end - 24k h), once published
            return end - timedelta(hours=24 * k) + timedelta(hours=6) <= t

        assert public_by_t(n)
        assert n == 1 or not public_by_t(n - 1)  # and no staler than necessary
    t = datetime.combine(day - timedelta(days=1), datetime.min.time(), TZ).replace(hour=18).astimezone(UTC)
    assert lead_days_needed(t, end) == 2


def test_parse_previous_runs_keeps_only_requested_models_and_leads():
    data = {
        "timezone": "America/New_York",
        "hourly_units": {"temperature_2m_previous_day1_gfs_seamless": "°C"},
        "hourly": {
            "time": [0, 3600],
            "temperature_2m_previous_day1_gfs_seamless": [1.0, 2.0],
            "temperature_2m_previous_day2_gfs_seamless": [0.5, None],
            "temperature_2m_previous_day1_other_model": [9.0, 9.0],
            "temperature_2m_previous_day5_gfs_seamless": [9.0, 9.0],
            "temperature_2m_previous_day1_icon_seamless": [None, None],
        },
    }
    out = parse_previous_runs(data, ["gfs_seamless", "icon_seamless"], max_n=3)
    assert [s.system for s in out[1].series] == ["gfs_seamless"]
    assert np.isnan(out[2].series[0].temps[1])
    assert out[3].series == []
    assert out[1].timezone == "America/New_York"


def test_price_at_uses_only_past_prices_and_rejects_stale_ones():
    t = datetime(2026, 12, 10, 12, tzinfo=UTC)
    ts = int(t.timestamp())
    hist = [(ts - 7200, 0.30), (ts - 3600, 0.35), (ts + 60, 0.90)]
    assert price_at(hist, t) == 0.35
    assert price_at([(ts - 5 * 3600, 0.3)], t) is None
    assert price_at([], t) is None


def test_brier_and_blend_weight():
    assert brier([1.0, 0.0], 0) == 0.0
    assert brier([0.5, 0.5], 0) == 0.5
    # model perfect, market useless -> best weight is all model
    recs = [DecisionRecord(f"e{i}", "x", i % 2, [1.0 - i % 2, float(i % 2)], [0.5, 0.5]) for i in range(10)]
    w, b = best_blend_weight(recs)
    assert w == 1.0 and b == 0.0


def _event(day):
    labels = [(None, 49)] + [(lo, lo + 1) for lo in range(50, 68, 2)] + [(68, None)]
    markets = []
    for i, (lo, hi) in enumerate(labels):
        label = f"{hi}°F or below" if lo is None else f"{lo}°F or higher" if hi is None else f"{lo}-{hi}°F"
        markets.append(MarketSpec(f"m{i}", f"c{i}", Bucket(lo, hi, label), f"y{i}", f"n{i}", 0.001, 5, 0.01, 1,
                                  False, True, 1.0 if i == 5 else 0.0))
    return EventSpec("ev1", "slug", f"Highest temperature in NYC on {day:%B} {day.day}?", "NYC", "high", "F",
                     "KLGA", day, markets, closed=True)


def _replay(prices: dict[str, float]) -> tuple[BacktestResult, Config]:
    day = date(2026, 12, 10)
    ev = _event(day)
    assert ev.winner_index() == 5
    # hourly obs for 12 days, true high 15C (59F, bucket 58-59) on the event day, 10C before
    lines = []
    start = datetime.combine(day - timedelta(days=12), datetime.min.time(), UTC)
    times = []
    for h in range(13 * 24 + 23):
        t = start + timedelta(hours=h, minutes=51)
        lh = t.astimezone(TZ).hour
        peak = 15.0 if t.astimezone(TZ).date() == day else 10.0
        c = peak - 6.0 + 6.0 * max(0.0, np.cos((lh - 15) / 24 * 2 * np.pi))
        tenths = int(round(c * 10))
        body = f"{tenths // 10:02d}/M01" if tenths >= 0 else f"M{-tenths // 10:02d}/M01"
        lines.append(f"METAR KLGA {t:%d%H%M}Z 00000KT 10SM CLR {body} A3000 RMK AO2 T{tenths:04d}1010")
        times.append(int(t.replace(minute=0).timestamp()))
    obs = parse_metar_text("\n".join(lines), now=start + timedelta(days=14))
    grid = np.arange(int(start.timestamp()), int((start + timedelta(days=14)).timestamp()), 3600, dtype=np.int64)

    def model_temp(ts, bias):
        t = datetime.fromtimestamp(int(ts), UTC)
        lh = t.astimezone(TZ).hour
        peak = 15.0 if t.astimezone(TZ).date() == day else 10.0
        return peak - 6.0 + 6.0 * max(0.0, np.cos((lh - 15) / 24 * 2 * np.pi)) + bias

    fsets = {}
    for n in (1, 2, 3):
        series = [Series(f"det:m{k}", f"m{k}", "det", grid, np.array([model_temp(ts, b) for ts in grid]))
                  for k, b in enumerate((-0.3, 0.0, 0.2, 0.4))]
        fsets[n] = ForecastSet(datetime.now(UTC), "America/New_York", series)
    hist = {tok: [(int((start + timedelta(hours=h)).timestamp()), p) for h in range(14 * 24)] for tok, p in prices.items()}
    cfg = Config()
    res = BacktestResult(1)
    simulate_event(ev, TZ, obs, fsets, hist, cfg, half_spread=0.02, bankroll=1000.0, result=res)
    return res, cfg


def _mispriced() -> dict[str, float]:
    # market mis-prices: puts 60% on 60-61 and only 10% on the true 58-59 bucket
    prices = {f"y{i}": 0.03 for i in range(11)}
    prices["y5"] = 0.10
    prices["y6"] = 0.60
    return prices


def test_synthetic_replay_scores_and_trades_without_future_data():
    res, cfg = _replay(_mispriced())
    assert len(res.records) == 4  # all four decision times priced
    assert all(r.market is not None for r in res.records)
    for r in res.records:
        assert brier(r.model, r.winner) < brier(r.market, r.winner)
    assert res.trades, "expected the mispriced buckets to be traded"
    assert any(t.label == "58-59°F" and t.outcome == "YES" and t.pnl > 0 for t in res.trades)
    for t in res.trades:
        assert t.cost <= cfg.risk.max_trade_usd + 1e-6
    assert sum(t.cost for t in res.trades if t.decision == "day of 12:00") <= cfg.risk.max_event_frac * 1000 + 1e-6


def test_thin_books_are_neither_scored_nor_traded():
    """An empty book's midpoint (e.g. 50c on a dead bucket) is not a price anyone could trade at."""
    prices = _mispriced()
    prices["y9"] = 0.50  # bid ~0, ask ~1: bucket prices now add up to $1.44
    res, _ = _replay(prices)
    assert len(res.records) == 4
    assert all(r.market is None for r in res.records)
    assert res.trades == []
    assert sum(v for k, v in res.skipped.items() if k.startswith("thin order books")) == 4
