"""Walk-forward backtest on resolved markets, without hindsight.

For every resolved event and several decision times T, rebuild exactly what the
bot could have known at T:

* airport reports observed before T (less a publication delay);
* weather-model runs issued before T (Open-Meteo "previous runs": each hour's
  forecast from a run at least N days older, with N chosen so even the last
  hour of the target day comes from a run that was public by T);
* Polymarket's own price at T (hourly price history).

The live model then prices the buckets. We score it against the market
(Brier score, the same yardstick as the dashboard) and simulate the trades the
live strategy would have placed. Each entry pays an assumed half-spread above
the market price plus the taker fee, and is held to resolution.

What this cannot show: queue position, real depth (books are thin: median
best-ask depth is a few dollars), or other traders reacting to our orders.
Treat profits here as an upper bound and losses as real.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
import zlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from .config import Config
from .forecast import ForecastSet, Series
from .http import Http, HttpError, RateGate
from .metar import MetarClient, Obs, local_day_bounds
from .model import estimate_climate, predict
from .polymarket import Book, Polymarket
from .rules import EventSpec, RuleError, parse_event, taker_fee_per_share
from .strategy import find_opportunities, kelly_stake, plan_fill

log = logging.getLogger(__name__)

PREV_RUNS_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
PRICE_URL = "https://data-api.polymarket.com/v2/prices-history"

# (label, day offset from the event day, local hour)
DECISIONS: tuple[tuple[str, int, int], ...] = (
    ("day before 18:00", -1, 18),
    ("day of 08:00", 0, 8),
    ("day of 12:00", 0, 12),
    ("day of 15:00", 0, 15),
)
RUN_AVAILABLE_AFTER_H = 6.0  # a model run is public a few hours after its start time
OBS_DELAY = timedelta(minutes=10)  # a METAR reaches the API a few minutes after observation
MAX_PRICE_AGE = timedelta(hours=3)
# Polymarket's price history is the order-book midpoint. A bucket with no real quotes (bid ~0c,
# ask far above) has a meaningless midpoint, e.g. 50c on a bucket that is already dead. Such
# prices make the market look wrong and fake fills look profitable, so a decision counts only
# when the event's bucket prices add up to about $1, as healthy books do.
HEALTHY_PRICE_SUM = (0.95, 1.10)
METAR_ARCHIVE_DAYS = 15

_PREV_KEY = re.compile(r"^temperature_2m_previous_day(\d+)(?:_([a-z0-9_]+))?$")


def lead_days_needed(t: datetime, day_end: datetime) -> int:
    """Smallest N such that every hour of the target day comes from a run that was public at ``t``.

    ``previous_dayN`` at valid hour v comes from a run started at most ``v - 24N`` hours.
    """
    hours = (day_end - t).total_seconds() / 3600.0 + RUN_AVAILABLE_AFTER_H
    return max(1, math.ceil(hours / 24.0))


def parse_previous_runs(data: dict, models: list[str], max_n: int) -> dict[int, ForecastSet]:
    units = data.get("hourly_units") or {}
    hourly = data.get("hourly") or {}
    times = np.asarray(hourly.get("time") or [], dtype=np.int64)
    if times.size == 0:
        raise RuntimeError("previous-runs API returned no hourly data")
    tz = data.get("timezone") or "GMT"
    out: dict[int, list[Series]] = {n: [] for n in range(1, max_n + 1)}
    for key, values in hourly.items():
        m = _PREV_KEY.match(key)
        if not m:
            continue
        n = int(m.group(1))
        system = m.group(2) or (models[0] if len(models) == 1 else None)
        if n not in out or system not in models:
            continue
        if units.get(key, "°C") != "°C":
            raise RuntimeError(f"unexpected unit for {key}: {units.get(key)!r}")
        temps = np.array([np.nan if v is None else float(v) for v in values], dtype=np.float64)
        if np.all(np.isnan(temps)):
            continue
        out[n].append(Series(f"det:{system}:d{n}", system, "det", times, temps))
    return {n: ForecastSet(datetime.now(UTC), tz, s) for n, s in out.items()}


class DiskCache:
    """Responses for past, immutable data (old forecast runs, old prices) are cached on disk."""

    def __init__(self, root: str | None):
        self.root = Path(root) if root else None
        if self.root:
            self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path | None:
        if not self.root:
            return None
        return self.root / (hashlib.sha1(key.encode()).hexdigest() + ".json")

    def get(self, key: str):
        p = self._path(key)
        if p and p.exists():
            return json.loads(p.read_text())
        return None

    def put(self, key: str, value) -> None:
        p = self._path(key)
        if p:
            p.write_text(json.dumps(value))


def _get_json_patient(http: Http, url: str, params: dict, tries: int = 4):
    """GET with short, bounded waits on 429 (never the multi-hour waits a server may ask for)."""
    for k in range(tries):
        try:
            return http.get_json(url, params=params)
        except HttpError as exc:
            if exc.status != 429 or k == tries - 1:
                raise
            wait = min(exc.retry_after or 2.0 * (k + 1), 10.0)
            if exc.retry_after and exc.retry_after > 60:
                raise  # a daily quota, not a burst limit: give up now
            time.sleep(wait)
    raise RuntimeError("unreachable")


class Sources:
    def __init__(self, http: Http, cache: DiskCache):
        self.http = http
        self.cache = cache
        self.om_gate = RateGate(0.4)

    def previous_runs(self, lat: float, lon: float, models: list[str], past_days: int, max_n: int) -> dict:
        params = {
            "latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "timezone": "auto", "timeformat": "unixtime",
            "hourly": ",".join(f"temperature_2m_previous_day{n}" for n in range(1, max_n + 1)),
            "models": ",".join(models), "past_days": past_days, "forecast_days": 1,
        }
        key = "prev:" + json.dumps(params, sort_keys=True) + datetime.now(UTC).strftime("%Y-%m-%d")
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        self.om_gate.wait()
        try:
            data = _get_json_patient(self.http, PREV_RUNS_URL, params)
        except HttpError as exc:
            if exc.status != 400 or len(models) == 1:
                raise
            # drop models this API does not carry
            good = []
            for m in models:
                self.om_gate.wait()
                try:
                    _get_json_patient(self.http, PREV_RUNS_URL, {**params, "models": m, "past_days": 1})
                    good.append(m)
                except HttpError as e2:
                    if e2.status != 400:
                        raise
                    log.warning("previous-runs API rejected model %s", m)
            if not good:
                raise
            self.om_gate.wait()
            data = _get_json_patient(self.http, PREV_RUNS_URL, {**params, "models": ",".join(good)})
            data["_models"] = good
        self.cache.put(key, data)
        return data

    def price_history(self, token_id: str, start: int, end: int) -> list[tuple[int, float]]:
        key = f"px:{token_id}:{start}:{end}"
        hit = self.cache.get(key)
        if hit is not None:
            return [tuple(x) for x in hit]
        out: list[tuple[int, float]] = []
        params: dict = {"tokenId": token_id, "start": start, "end": end, "bucketSeconds": 3600}
        for _ in range(20):
            d = _get_json_patient(self.http, PRICE_URL, params)
            for p in d.get("data") or []:
                out.append((int(p["timestamp"]), float(p["price"])))
            nxt = (d.get("pagination") or {}).get("next_cursor")
            if not nxt:
                break
            params = {**params, "cursor": nxt}
        out.sort()
        self.cache.put(key, out)
        return out


def price_at(history: list[tuple[int, float]], t: datetime) -> float | None:
    ts = t.timestamp()
    best = None
    for when, p in history:
        if when <= ts:
            best = (when, p)
        else:
            break
    if best is None or ts - best[0] > MAX_PRICE_AGE.total_seconds():
        return None
    return best[1]


def synthetic_books(ev: EventSpec, prices: list[float | None], half_spread: float, depth_shares: float) -> dict[str, Book]:
    books: dict[str, Book] = {}
    for m, p in zip(ev.markets, prices):
        if p is None:
            continue
        def lv(x: float) -> float:
            return round(min(max(x, 0.001), 0.999), 3)
        books[m.yes_token] = Book(m.yes_token, [(lv(p - half_spread), depth_shares)], [(lv(p + half_spread), depth_shares)], 0)
        q = 1.0 - p
        books[m.no_token] = Book(m.no_token, [(lv(q - half_spread), depth_shares)], [(lv(q + half_spread), depth_shares)], 0)
    return books


def brier(probs: list[float] | np.ndarray, winner: int) -> float:
    return float(sum((p - (1.0 if i == winner else 0.0)) ** 2 for i, p in enumerate(probs)))


@dataclass
class Trade:
    event: str
    decision: str
    label: str
    outcome: str
    price: float
    shares: float
    cost: float  # incl. fee
    pnl: float
    edge: float
    locked: bool


@dataclass
class DecisionRecord:
    event: str
    decision: str
    winner: int
    model: list[float]
    market: list[float] | None  # normalised market probabilities, None if any bucket had no price


@dataclass
class BacktestResult:
    events: int
    records: list[DecisionRecord] = field(default_factory=list)
    trades: list[Trade] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)

    def skip(self, why: str) -> None:
        self.skipped[why] = self.skipped.get(why, 0) + 1


def simulate_event(
    ev: EventSpec,
    tz: ZoneInfo,
    obs: list[Obs],
    forecasts: dict[int, ForecastSet],
    histories: dict[str, list[tuple[int, float]]],
    cfg: Config,
    half_spread: float,
    bankroll: float,
    result: BacktestResult,
) -> None:
    winner = ev.winner_index()
    if winner is None:
        result.skip("not cleanly resolved")
        return
    live_ev = replace(ev, closed=False, markets=[replace(m, closed=False, accepting_orders=True) for m in ev.markets])
    _, day_end = local_day_bounds(ev.day, tz)
    for label, offset, hour in DECISIONS:
        t = datetime.combine(ev.day + timedelta(days=offset), datetime.min.time(), tz).replace(hour=hour).astimezone(UTC)
        n = lead_days_needed(t, day_end)
        fs = forecasts.get(n)
        if fs is None or not fs.series:
            result.skip(f"no forecast run {n} day(s) old")
            continue
        seen = [o for o in obs if o.time <= t - OBS_DELAY]
        clim = estimate_climate(seen, fs, tz, t.astimezone(tz).date(), cfg.model)
        pred = predict(
            kind=ev.kind, unit=ev.unit, buckets=ev.buckets, day=ev.day, tz=tz, now=t, obs=seen,
            det=fs, ens=None, climate=clim, cfg=cfg.model, seed=zlib.crc32(f"{ev.event_id}:{label}".encode()),
        )
        if pred.day_complete or not pred.reliable:
            result.skip("model not reliable at decision time")
            continue
        prices = [price_at(histories.get(m.yes_token, []), t) for m in ev.markets]
        market = None
        total = sum(prices) if all(p is not None for p in prices) else None
        if total is not None and HEALTHY_PRICE_SUM[0] <= total <= HEALTHY_PRICE_SUM[1]:
            market = [p / total for p in prices]
        result.records.append(DecisionRecord(ev.event_id, label, winner, [float(x) for x in pred.probs], market))
        if total is None:
            result.skip("missing market price (no trading simulated)")
            continue
        if market is None:
            result.skip("thin order books: prices don't add up to ~$1 (not scored, no trading)")
            continue
        books = synthetic_books(live_ev, prices, half_spread, depth_shares=10_000)
        opps, _ = find_opportunities(live_ev, pred, books, cfg.strategy)
        event_budget = cfg.risk.max_event_frac * bankroll
        for opp in opps:
            usd = min(kelly_stake(opp, bankroll, cfg.strategy), cfg.risk.max_trade_usd,
                      cfg.risk.max_market_usd, event_budget)
            if usd < cfg.risk.min_order_usd:
                continue
            m = opp.market
            shares, notional, fee = plan_fill(opp.levels, usd, m.fee_rate, m.fee_exponent)
            if shares <= 0:
                continue
            idx = ev.markets.index(next(x for x in ev.markets if x.market_id == m.market_id))
            won = (idx == winner) == (opp.outcome == "YES")
            pnl = (shares if won else 0.0) - notional - fee
            event_budget -= notional + fee
            result.trades.append(Trade(ev.event_id, label, m.bucket.label, opp.outcome, notional / shares, shares,
                                       notional + fee, pnl, opp.edge, opp.locked))


def run_backtest(
    days: int = 5,
    half_spread: float = 0.025,
    bankroll: float = 1000.0,
    cfg: Config | None = None,
    cache_dir: str | None = "data/backtest_cache",
    max_events: int = 0,
    progress: Callable[[str], None] = print,
) -> BacktestResult:
    cfg = cfg or Config()
    http = Http()
    pm = Polymarket(http)
    metar = MetarClient(http)
    src = Sources(http, DiskCache(cache_dir))
    now = datetime.now(UTC)

    progress(f"Listing markets resolved in the last {days} days...")
    raw = pm.list_events(closed=True, end_date_min=now - timedelta(days=days + 1))
    events: list[EventSpec] = []
    res = BacktestResult(0)
    for e in raw:
        try:
            ev = parse_event(e)
        except (RuleError, KeyError, TypeError, ValueError):
            res.skip("rules not METAR-based / unparsable")
            continue
        if ev.winner_index() is None:
            res.skip("not cleanly resolved")
            continue
        if not (now.date() - timedelta(days=days) <= ev.day < now.date()):
            continue
        events.append(ev)
    events.sort(key=lambda x: (x.day, x.title))
    if max_events and len(events) > max_events:
        step = len(events) / max_events
        events = [events[int(i * step)] for i in range(max_events)]
    res.events = len(events)
    stations = sorted({ev.station for ev in events})
    progress(f"{len(events)} resolved events at {len(stations)} stations.")

    info = metar.station_info(stations)
    progress(f"Loading Polymarket price history for {sum(len(e.markets) for e in events)} buckets...")
    jobs = []
    for ev in events:
        start = int(datetime.combine(ev.day - timedelta(days=2), datetime.min.time(), UTC).timestamp())
        end = int(datetime.combine(ev.day + timedelta(days=2), datetime.min.time(), UTC).timestamp())
        jobs += [(m.yes_token, start, end) for m in ev.markets]
    histories: dict[str, list[tuple[int, float]]] = {}

    def load(job):
        try:
            return job[0], src.price_history(*job)
        except Exception as exc:  # noqa: BLE001 - one missing history must not stop the backtest
            log.warning("price history failed for %s: %s", job[0][:12], exc)
            return job[0], []

    with ThreadPoolExecutor(max_workers=6) as pool:
        for k, (tok, hist) in enumerate(pool.map(load, jobs), 1):
            histories[tok] = hist
            if k % 500 == 0:
                progress(f"  ...{k}/{len(jobs)}")

    max_n = 3
    past_days = min(92, days + cfg.model.bias_days + 3)
    progress(f"Loading archived forecast runs for {len(stations)} stations...")
    forecasts: dict[str, dict[int, ForecastSet]] = {}
    tzs: dict[str, ZoneInfo] = {}
    for s in stations:
        if s not in info:
            continue
        try:
            data = src.previous_runs(info[s]["lat"], info[s]["lon"], cfg.model.deterministic_models, past_days, max_n)
        except HttpError as exc:
            if exc.status == 429:
                raise RuntimeError("Open-Meteo daily quota exhausted for this IP; try again after 00:00 UTC "
                                   "or set OPEN_METEO_API_KEY") from exc
            log.warning("forecast archive failed for %s: %s", s, exc)
            continue
        models = data.get("_models") or cfg.model.deterministic_models
        forecasts[s] = parse_previous_runs(data, models, max_n)
        tzs[s] = ZoneInfo(data.get("timezone") or "UTC")

    progress("Loading airport reports (15-day archive, takes a few minutes)...")
    obs = metar.fetch([s for s in stations if s in info], hours=24 * METAR_ARCHIVE_DAYS, now=now)

    progress("Replaying decisions...")
    for ev in events:
        if ev.station not in forecasts or ev.station not in tzs:
            res.skip("no station data")
            continue
        simulate_event(ev, tzs[ev.station], obs.get(ev.station, []), forecasts[ev.station], histories, cfg,
                       half_spread, bankroll, res)
    return res


# ---------------------------------------------------------------- reporting
def _bootstrap_ci(trades: list[Trade], n_boot: int = 2000, seed: int = 7) -> tuple[float, float] | None:
    """90% interval for ROI, resampling whole events (trades in one event are not independent)."""
    by_event: dict[str, list[Trade]] = {}
    for t in trades:
        by_event.setdefault(t.event, []).append(t)
    groups = list(by_event.values())
    if len(groups) < 10:
        return None
    rng = np.random.default_rng(seed)
    pnl = np.array([sum(t.pnl for t in g) for g in groups])
    cost = np.array([sum(t.cost for t in g) for g in groups])
    rois = []
    for _ in range(n_boot):
        idx = rng.integers(0, len(groups), len(groups))
        c = cost[idx].sum()
        if c > 0:
            rois.append(pnl[idx].sum() / c)
    return float(np.percentile(rois, 5)), float(np.percentile(rois, 95))


def best_blend_weight(records: list[DecisionRecord]) -> tuple[float, float] | None:
    """Model weight w in w*model + (1-w)*market with the lowest Brier score (and that score)."""
    paired = [r for r in records if r.market is not None]
    if not paired:
        return None
    best = None
    for w in np.linspace(0.0, 1.0, 21):
        b = float(np.mean([brier([w * a + (1 - w) * b for a, b in zip(r.model, r.market)], r.winner) for r in paired]))
        if best is None or b < best[1]:
            best = (float(w), b)
    return best


def report(res: BacktestResult, cfg: Config, half_spread: float) -> str:
    lines = []
    w = cfg.strategy.model_weight
    lines.append(f"Backtest: {res.events} resolved events; entries pay +{half_spread * 100:.1f}c over the market price plus fee.")
    lines.append("")
    lines.append(f"{'decision time':18} {'n':>5} {'Brier model':>12} {'market':>8} {'blend':>8} {'trades':>7} {'staked $':>9} {'P&L $':>8} {'ROI':>7} {'win%':>6}")
    for label, *_ in DECISIONS + (("ALL", 0, 0),):
        recs = [r for r in res.records if label == "ALL" or r.decision == label]
        paired = [r for r in recs if r.market is not None]
        tr = [t for t in res.trades if label == "ALL" or t.decision == label]
        bm = np.mean([brier(r.model, r.winner) for r in paired]) if paired else float("nan")
        bk = np.mean([brier(r.market, r.winner) for r in paired]) if paired else float("nan")
        bb = (np.mean([brier([w * a + (1 - w) * b for a, b in zip(r.model, r.market)], r.winner) for r in paired])
              if paired else float("nan"))
        staked = sum(t.cost for t in tr)
        pnl = sum(t.pnl for t in tr)
        roi = pnl / staked if staked else float("nan")
        wr = sum(1 for t in tr if t.pnl > 0) / len(tr) if tr else float("nan")
        lines.append(f"{label:18} {len(paired):5d} {bm:12.4f} {bk:8.4f} {bb:8.4f} {len(tr):7d} {staked:9.0f} {pnl:8.0f} "
                     f"{roi * 100:6.1f}% {wr * 100:5.0f}%")
    lines.append("")
    lines.append("Brier score: lower is better (0 = perfect).")
    ci = _bootstrap_ci(res.trades)
    if ci:
        lines.append(f"ROI 90% interval (resampling events): {ci[0] * 100:+.1f}% to {ci[1] * 100:+.1f}%")
    bw = best_blend_weight(res.records)
    if bw:
        lines.append(f"Best model weight in the blend on this sample: {bw[0]:.2f} (Brier {bw[1]:.4f}; configured {w:.2f})")
    locked = [t for t in res.trades if t.locked]
    if locked:
        lines.append(f"Locked-outcome trades: {len(locked)}, P&L ${sum(t.pnl for t in locked):.2f}")
    if res.skipped:
        lines.append("Skipped: " + ", ".join(f"{v} {k}" for k, v in sorted(res.skipped.items())))
    return "\n".join(lines)
