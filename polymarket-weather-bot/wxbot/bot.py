"""Main trading loop."""
from __future__ import annotations

import logging
import math
import time
import zlib
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from .broker import LiveBroker, PaperBroker, check_geoblock
from .config import LIVE_CONFIRM_PHRASE, Config
from .db import Store
from .forecast import ForecastSet, OpenMeteo, RateLimited
from .http import Http
from .metar import MetarClient, Obs, day_observations, local_day_bounds
from .model import Prediction, StationClimate, estimate_climate, predict
from .polymarket import Book, Polymarket
from .rules import EventSpec, RuleError, bucket_index, tenths_to_unit
from .strategy import (
    RiskState,
    evaluate_exit,
    fair_yes,
    find_opportunities,
    fit_blend_weight,
    kelly_stake,
    market_mid,
    plan_fill,
    risk_budget,
)

log = logging.getLogger(__name__)

LEAD_CLASSES = ((0.0, 6.0), (6.0, 30.0), (30.0, 200.0))
# Trading stops while this machine's clock is further than this from the API servers' clocks.
MAX_CLOCK_SKEW_S = 120.0


@dataclass
class Station:
    icao: str
    lat: float
    lon: float
    name: str
    tz: ZoneInfo | None = None


def lead_class(h: float) -> tuple[float, float]:
    for lo, hi in LEAD_CLASSES:
        if lo <= h < hi:
            return lo, hi
    return LEAD_CLASSES[-1]


class Bot:
    def __init__(self, cfg: Config, dry_run: bool = False):
        self.cfg = cfg
        self.dry_run = dry_run
        self.http = Http()
        self.pm = Polymarket(self.http)
        self.metar = MetarClient(self.http)
        self.om = OpenMeteo(self.http, cfg.open_meteo_key)
        self.store = Store(cfg.bot.db_path)
        self.mode = cfg.bot.mode
        self.broker = self._make_broker()

        self.events: dict[str, EventSpec] = {}
        self.rejected: dict[str, str] = {}
        self.last_discovery = 0.0
        self.stations: dict[str, Station] = {}
        self.det: dict[str, ForecastSet] = {}
        self.ens: dict[str, ForecastSet] = {}
        self.climate: dict[str, tuple[StationClimate, float]] = {}
        self.obs: dict[str, list[Obs]] = {}
        self.obs_full_ts: dict[str, float] = {}
        self.obs_hist_ts: dict[str, float] = {}
        self.resolve_check_ts: dict[str, float] = {}
        self.calib: dict[tuple[float, float], float] = {}
        self.calib_ts = 0.0
        self.notes: dict[str, str] = {}
        self._clock_warned = 0.0
        self.new_predictions: dict[str, int] = {}
        self.history_batch = 8  # stale stations whose 12-day METAR history is reloaded per cycle
        self.unredeemed_usd = 0.0  # live: winnings of resolved markets still held as tokens
        self.active: list[EventSpec] = []
        self.blend_prior = cfg.strategy.model_weight
        self.blend_info: dict = {"weight": cfg.strategy.model_weight, "events": 0, "raw": None}

    # ------------------------------------------------------------------ setup
    def _make_broker(self):
        if self.mode == "paper":
            return PaperBroker()
        if self.cfg.live.confirm != LIVE_CONFIRM_PHRASE:
            raise SystemExit(f'Live mode refused: set [live] confirm = "{LIVE_CONFIRM_PHRASE}" in config.toml')
        if not self.cfg.private_key:
            raise SystemExit("Live mode refused: POLYMARKET_PRIVATE_KEY is not set")
        allowed, detail = check_geoblock(self.http)
        if not allowed:
            raise SystemExit(f"Live mode refused: {detail}")
        log.warning("LIVE TRADING ENABLED (%s)", detail)
        return LiveBroker(self.cfg.private_key, self.cfg.wallet)

    # ------------------------------------------------------------------ loop
    def run_forever(self) -> None:
        log.info("wxbot starting in %s mode%s", self.mode.upper(), " (dry run)" if self.dry_run else "")
        while True:
            started = time.time()
            try:
                self.cycle()
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop must survive anything
                log.exception("cycle failed")
                self.store.error("cycle", repr(exc))
            next_full = started + max(5.0, float(self.cfg.bot.cycle_seconds))
            fast = self.cfg.bot.fast_poll_seconds
            while True:
                wait = next_full - time.time()
                if wait <= 0:
                    break
                time.sleep(min(wait, fast) if fast > 0 else wait)
                if fast > 0 and next_full - time.time() > 3:
                    self.fast_step()

    def fast_step(self) -> list[str]:
        """Act on new airport reports within seconds instead of waiting for the next full cycle.

        The edge here is speed on near-certainties: a new report can rule buckets out or lock the
        day's outcome, and the order books take a while to catch up.
        """
        try:
            changed = self.poll_new_reports()
            if changed:
                log.info("new reports from %s: re-pricing their markets", ", ".join(changed))
                self.fast_cycle(changed)
            return changed
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("fast step failed")
            self.store.error("fast", repr(exc))
            return []

    def poll_new_reports(self) -> list[str]:
        stations = sorted({ev.station for ev in self.active if ev.station in self.obs_hist_ts})
        if not stations:
            return []
        fresh = self.metar.fetch(stations, 2, datetime.now(UTC))
        changed = []
        for icao in stations:
            old = self.obs.get(icao, [])
            seen = {o.raw for o in old}
            new = [o for o in fresh.get(icao, []) if o.raw not in seen]
            if not new:
                continue
            self.obs[icao] = sorted(old + new, key=lambda o: o.time)
            if any(o.routine for o in new):  # SPECI reports never count for resolution
                changed.append(icao)
        return changed

    def clock_ok(self) -> bool:
        """False while the system clock is off (e.g. a Raspberry Pi before NTP has synced).

        The model reads "how much of the local day is left" from the clock, so a wrong clock means
        wrong probabilities; nothing is bought, sold or settled until it agrees with the servers.
        """
        skew = self.http.clock.skew()
        if skew is None or abs(skew) <= MAX_CLOCK_SKEW_S:
            self.notes.pop("clock", None)
            return True
        msg = (f"system clock is {abs(skew):.0f}s {'ahead of' if skew > 0 else 'behind'} the servers; "
               "trading paused until it is corrected (check NTP / timedatectl)")
        self.notes["clock"] = msg
        if time.time() - self._clock_warned > 600:
            self._clock_warned = time.time()
            log.warning(msg)
            self.store.error("clock", msg)
        return False

    def fast_cycle(self, stations: list[str]) -> None:
        now = datetime.now(UTC)
        evs = [ev for ev in self.active if ev.station in set(stations)]
        preds: dict[str, Prediction] = {}
        self.new_predictions = {}
        for ev in evs:
            p = self.predict_event(ev, now)
            if p is not None:
                preds[ev.event_id] = p
        ids = set(preds)
        tokens = [t for ev in evs if ev.event_id in ids for m in ev.markets for t in (m.yes_token, m.no_token)]
        tokens += [p["token_id"] for p in self.store.open_positions(self.mode) if p["event_id"] in ids]
        books = self.pm.books(tokens) if tokens else {}
        rows = self.build_signals(evs, preds, books)
        if not self.dry_run and self.clock_ok():
            self.manage_exits(preds, books)
            self.enter_trades(evs, preds, books)
        self.store.replace_signals_for([ev.event_id for ev in evs], rows)

    def cycle(self) -> dict:
        t0 = time.time()
        now = datetime.now(UTC)
        if t0 - self.last_discovery > self.cfg.bot.discovery_minutes * 60 or not self.events:
            self.discover()
        positions = self.store.open_positions(self.mode)
        active = self.select_events(now, {p["event_id"] for p in positions})
        self.active = active
        stations = sorted({ev.station for ev in active})
        self.ensure_stations(stations)
        self.refresh_forecasts([s for s in stations if s in self.stations])
        self.refresh_obs([s for s in stations if s in self.stations], now)
        self.refresh_calibration()

        preds: dict[str, Prediction] = {}
        self.new_predictions = {}
        for ev in active:
            try:
                p = self.predict_event(ev, now)
                if p is not None:
                    preds[ev.event_id] = p
            except Exception as exc:  # noqa: BLE001
                log.exception("prediction failed for %s", ev.title)
                self.store.error(f"predict {ev.title}", repr(exc))

        tokens = [t for ev in active if ev.event_id in preds for m in ev.markets for t in (m.yes_token, m.no_token)]
        tokens += [p["token_id"] for p in positions]
        books = self.pm.books(tokens) if tokens else {}

        signal_rows = self.build_signals(active, preds, books)
        if not self.dry_run and self.clock_ok():
            if self.mode == "live":
                self.unredeemed_usd = self._unredeemed_value()
            if self.store.equity_baseline(self.mode, 0) is None:
                self.mark_and_snapshot(preds, books)  # starting point, before the first trade
            self.manage_exits(preds, books)
            self.enter_trades(active, preds, books)
            self.settle(now, preds)
            self.mark_and_snapshot(preds, books)
            if self.mode == "live":
                self.reconcile_live()
        self.store.replace_signals(signal_rows)
        skew = self.http.clock.skew()
        stats = {
            "ts": time.time(),
            "mode": self.mode,
            "dry_run": self.dry_run,
            "cycle_ms": int((time.time() - t0) * 1000),
            "events_listed": len(self.events),
            "events_active": len(active),
            "events_predicted": len(preds),
            "events_rejected": len(self.rejected),
            "stations": len(stations),
            "ensemble_blocked_until": (self.om.blocked_until.get("ensemble").isoformat() if self.om.blocked_until.get("ensemble") else None),
            "forecast_blocked_until": (self.om.blocked_until.get("forecast").isoformat() if self.om.blocked_until.get("forecast") else None),
            "calibration": {f"{lo:g}-{hi:g}h": round(v, 3) for (lo, hi), v in self.calib.items()},
            "blend": self.blend_info,
            "clock_skew_s": None if skew is None else round(skew, 1),
            "notes": dict(list(self.notes.items())[-20:]),
        }
        self.store.set("heartbeat", stats)
        return stats

    # ------------------------------------------------------------------ discovery
    def discover(self) -> None:
        specs, rejected = self.pm.open_temperature_events()
        self.events = {e.event_id: e for e in specs}
        self.rejected = rejected
        self.last_discovery = time.time()
        for ev in specs:
            self.store.upsert_event(ev)
        self.store.set("rejected_events", list(rejected.values())[:200])
        log.info("discovery: %d tradable events, %d refused", len(specs), len(rejected))

    def local_today(self, station: str, now: datetime) -> date | None:
        st = self.stations.get(station)
        if st is None or st.tz is None:
            return None
        return now.astimezone(st.tz).date()

    def tradable_day(self, ev: EventSpec, now: datetime) -> bool:
        """Markets for the station's local today (and earlier days still open) are traded; later days
        only up to ``strategy.trade_days_ahead``. Later days are still priced and shown."""
        today = self.local_today(ev.station, now)
        return today is not None and ev.day <= today + timedelta(days=self.cfg.strategy.trade_days_ahead)

    def _within_trade_horizon(self, ts: float, day: str, station: str) -> bool:
        st = self.stations.get(station)
        if st is None or st.tz is None:
            return False
        made_on = datetime.fromtimestamp(ts, st.tz).date()
        return (date.fromisoformat(day) - made_on).days <= self.cfg.strategy.trade_days_ahead

    def select_events(self, now: datetime, position_events: set[str]) -> list[EventSpec]:
        out = []
        block = {c.lower() for c in self.cfg.bot.city_blocklist}
        for ev in self.events.values():
            if ev.event_id in position_events:
                out.append(ev)
                continue
            if ev.kind not in self.cfg.bot.kinds or ev.city.lower() in block or ev.closed:
                continue
            today = self.local_today(ev.station, now)
            if today is None:
                # unknown timezone yet: use a generous UTC window so the station gets set up
                today = now.date()
            if today - timedelta(days=1) <= ev.day <= today + timedelta(days=self.cfg.bot.max_days_ahead):
                out.append(ev)
        # events with open positions that dropped out of the open listing (resolved/closed)
        known = {e.event_id for e in out}
        for eid in position_events - known:
            try:
                ev = self.pm.get_event(eid)
                self.events[eid] = ev
                out.append(ev)
            except (RuleError, Exception) as exc:  # noqa: BLE001
                self.store.error("select_events", f"cannot load event {eid}: {exc}")
        return out

    # ------------------------------------------------------------------ data
    def ensure_stations(self, icaos: list[str]) -> None:
        missing = [s for s in icaos if s not in self.stations]
        if not missing:
            return
        try:
            info = self.metar.station_info(missing)
        except Exception as exc:  # noqa: BLE001
            self.store.error("stationinfo", repr(exc))
            return
        for icao, d in info.items():
            self.stations[icao] = Station(icao, d["lat"], d["lon"], d["name"])

    def refresh_forecasts(self, icaos: list[str]) -> None:
        mc = self.cfg.model
        now = datetime.now(UTC)
        t0 = time.time()
        n_det = n_ens = 0
        for icao in icaos:
            st = self.stations[icao]
            det = self.det.get(icao)
            if det is None or now - det.fetched_at > timedelta(minutes=mc.deterministic_refresh_minutes):
                try:
                    fs = self.om.deterministic(st.lat, st.lon, mc.deterministic_models, past_days=mc.bias_days + 1)
                    self.det[icao] = fs
                    n_det += 1
                    st.tz = ZoneInfo(fs.timezone)
                    self.climate.pop(icao, None)  # recompute with new model history
                except RateLimited as exc:
                    self.notes["open-meteo"] = str(exc)
                except Exception as exc:  # noqa: BLE001
                    self.store.error(f"forecast {icao}", repr(exc))
            if mc.use_ensemble:
                ens = self.ens.get(icao)
                if ens is None or now - ens.fetched_at > timedelta(minutes=mc.ensemble_refresh_minutes):
                    try:
                        self.ens[icao] = self.om.ensemble(st.lat, st.lon, mc.ensemble_models)
                        n_ens += 1
                    except RateLimited as exc:
                        self.notes["open-meteo-ensemble"] = str(exc)
                    except Exception as exc:  # noqa: BLE001
                        self.store.error(f"ensemble {icao}", repr(exc))
        if n_det or n_ens:
            log.info("forecasts refreshed: %d deterministic, %d ensemble (%.0fs)", n_det, n_ens, time.time() - t0)

    def refresh_obs(self, icaos: list[str], now: datetime) -> None:
        hist_hours = 24 * (self.cfg.model.bias_days + 2)
        t = time.time()
        # Stations never loaded get their history now (nothing can be priced without it); the
        # 6-hourly reloads are slow (paged), so those are spread over cycles.
        never = [s for s in icaos if s not in self.obs_hist_ts]
        stale = sorted((s for s in icaos if s in self.obs_hist_ts and t - self.obs_hist_ts[s] > 6 * 3600),
                       key=lambda s: self.obs_hist_ts[s])[:self.history_batch]
        need_hist = never + stale
        need_full = [s for s in icaos if s not in need_hist and t - self.obs_full_ts.get(s, 0) > 900]
        rest = [s for s in icaos if s not in need_hist and s not in need_full]
        for group, hours in ((need_hist, hist_hours), (need_full, 30), (rest, 3)):
            if not group:
                continue
            t0 = time.time()
            if hours == hist_hours:
                log.info("loading %d days of METAR history for %d stations...", hours // 24, len(group))
            try:
                fresh = self.metar.fetch(group, hours, now)
            except Exception as exc:  # noqa: BLE001
                self.store.error("metar", repr(exc))
                continue
            if hours == hist_hours:
                log.info("METAR history loaded (%.0fs)", time.time() - t0)
            cutoff = now - timedelta(hours=hours)
            for icao in group:
                old = self.obs.get(icao, [])
                new = fresh.get(icao, [])
                if hours >= 30:
                    # authoritative view of the window: replace, so corrections supersede originals
                    keep = [o for o in old if o.time < cutoff]
                    merged = keep + new
                else:
                    seen = {o.raw for o in old}
                    merged = old + [o for o in new if o.raw not in seen]
                horizon = now - timedelta(days=self.cfg.model.bias_days + 3)
                self.obs[icao] = sorted((o for o in merged if o.time >= horizon), key=lambda o: o.time)
                if hours == hist_hours:
                    self.obs_hist_ts[icao] = t
                    self.obs_full_ts[icao] = t
                    self.climate.pop(icao, None)
                elif hours == 30:
                    self.obs_full_ts[icao] = t

    def station_climate(self, icao: str, now: datetime) -> StationClimate | None:
        st = self.stations.get(icao)
        if st is None or st.tz is None or icao not in self.obs_hist_ts:
            return None  # need the station's recent history before pricing anything
        cached = self.climate.get(icao)
        if cached and time.time() - cached[1] < 3 * 3600:
            return cached[0]
        clim = estimate_climate(self.obs.get(icao, []), self.det.get(icao), st.tz, now.astimezone(st.tz).date(), self.cfg.model)
        self.climate[icao] = (clim, time.time())
        return clim

    def refresh_calibration(self) -> None:
        if time.time() - self.calib_ts < 3600:
            return
        self.calib_ts = time.time()
        sc = self.cfg.strategy
        if sc.learn_blend:
            # learn from the same kind of decisions the bot trades (by default: on the market's local day)
            samples = self.store.blend_samples(time.time() - 45 * 86400, keep=self._within_trade_horizon)
            w, n, raw = fit_blend_weight(samples, self.blend_prior, sc.blend_prior_events)
            if n and abs(w - sc.model_weight) > 1e-9:
                log.info("blend weight %.2f -> %.2f (%d resolved events, best fit %.2f)", sc.model_weight, w, n, raw)
            sc.model_weight = w
            self.blend_info = {"weight": round(w, 3), "events": n, "raw": raw}
        if not self.cfg.model.learn_calibration:
            return
        for lo, hi in LEAD_CLASSES:
            samples = self.store.calibration_samples(lo, hi)
            k = 10.0
            zz = 0.0
            for mean, sd, y in samples:
                z = (y - mean) / max(sd, 0.5)
                zz += min(z * z, 36.0)
            mult = math.sqrt((zz + k) / (len(samples) + k))
            self.calib[(lo, hi)] = min(max(mult, 0.8), 1.8)

    # ------------------------------------------------------------------ model
    def predict_event(self, ev: EventSpec, now: datetime) -> Prediction | None:
        st = self.stations.get(ev.station)
        if st is None or st.tz is None:
            return None
        clim = self.station_climate(ev.station, now)
        if clim is None:
            return None
        max_age = timedelta(hours=self.cfg.model.max_forecast_age_hours)
        det = self.det.get(ev.station)
        ens = self.ens.get(ev.station)
        det = det if det and now - det.fetched_at <= max_age else None
        ens = ens if ens and now - ens.fetched_at <= max_age else None
        start, _ = local_day_bounds(ev.day, st.tz)
        peak = start + timedelta(hours=15 if ev.kind == "high" else 6)
        approx_lead = max(0.0, (peak - now).total_seconds() / 3600.0)
        mult = self.calib.get(lead_class(approx_lead), 1.0)
        seed = zlib.crc32(f"{ev.event_id}:{int(now.timestamp() // 600)}".encode())
        pred = predict(
            kind=ev.kind, unit=ev.unit, buckets=ev.buckets, day=ev.day, tz=st.tz, now=now,
            obs=self.obs.get(ev.station, []), det=det, ens=ens, climate=clim, cfg=self.cfg.model,
            calib_mult=mult, seed=seed,
        )
        if pred.day_complete and pred.final_index is not None and pred.obs_value is not None:
            self.store.set_event_observed(ev.event_id, pred.obs_value, pred.final_index)
        if not pred.day_complete and time.time() - self.store.last_prediction_ts(ev.event_id) > 1800:
            self.new_predictions[ev.event_id] = self.store.add_prediction(ev.event_id, pred, [None] * len(ev.markets))
        return pred

    # ------------------------------------------------------------------ signals
    def build_signals(self, active: list[EventSpec], preds: dict[str, Prediction], books: dict[str, Book]) -> list[dict]:
        rows: list[dict] = []
        ts = time.time()
        now = datetime.now(UTC)
        for ev in active:
            pred = preds.get(ev.event_id)
            if pred is None:
                continue
            row_id = self.new_predictions.get(ev.event_id)
            if row_id is not None:
                # market's own probabilities at prediction time (for the model-vs-market Brier score)
                mids = [market_mid(books.get(m.yes_token), self.cfg.strategy) for m in ev.markets]
                self.store.set_prediction_market(row_id, mids)
            _, diag = find_opportunities(ev, pred, books, self.cfg.strategy)
            if not pred.reliable:
                rows.append({"ts": ts, "event_id": ev.event_id, "market_id": "", "city": ev.city, "kind": ev.kind,
                             "day": ev.day.isoformat(), "label": "", "outcome": "", "p_model": None, "p_fair": None,
                             "price": None, "edge": None, "action": "skip", "note": "; ".join(pred.notes) or "unreliable"})
            later = not self.tradable_day(ev, now)
            for d in diag:
                if d.get("action") == "candidate" and later:
                    d = {**d, "action": "watch", "note": "priced, not traded: only the local day's markets are traded"}
                elif (d.get("action") == "candidate" and not self.cfg.strategy.trade_model_edges
                      and not str(d.get("note", "")).startswith("LOCKED")):
                    d = {**d, "action": "watch", "note": "model edge, not traded (trade_model_edges = false): " + str(d.get("note", ""))}
                rows.append({"ts": ts, "event_id": ev.event_id, "city": ev.city, "kind": ev.kind, "day": ev.day.isoformat(), **d})
        rows.sort(key=lambda r: (r["edge"] is None, -(r["edge"] or 0.0)))
        return rows[:600]

    # ------------------------------------------------------------------ trading
    def _cash(self) -> float:
        return self.broker.cash() if self.mode == "live" else self.store.paper_cash(self.cfg.bot.paper_starting_cash)

    def _unredeemed_value(self) -> float:
        """Live only: resolved winning tokens not yet redeemed for USDC still belong to equity
        (otherwise every win would look like a loss until redemption and could trip the daily halt)."""
        pending: dict = self.store.get("unredeemed", {})
        total = 0.0
        changed = False
        for token, info in list(pending.items()):
            try:
                bal = self.broker.token_balance(token)
            except Exception as exc:  # noqa: BLE001
                self.store.error("unredeemed", repr(exc))
                total += float(info["shares"]) * float(info["payout"])
                continue
            if bal <= 1e-6:
                del pending[token]  # redeemed (by the bot or on polymarket.com)
                changed = True
                continue
            total += bal * float(info["payout"])
        if changed:
            self.store.set("unredeemed", pending)
        return total

    def _equity_cash(self, books: dict[str, Book]) -> tuple[float, float]:
        """(equity, spendable cash)."""
        cash = self._cash()
        value = self.unredeemed_usd
        for p in self.store.open_positions(self.mode):
            mark = _mark(books.get(p["token_id"]))
            if mark is None:
                mark = p["last_mark"] if p["last_mark"] is not None else float(p["cost"]) / max(float(p["shares"]), 1e-9)
            value += float(p["shares"]) * mark
        return cash + value, cash

    def halted(self, equity: float) -> tuple[bool, str]:
        if self.store.get("paused", False):
            return True, "paused from dashboard"
        today = datetime.now(UTC).date().isoformat()
        if self.store.get("halt_day") == today:
            return True, "daily loss limit hit"
        # Measured on *realized* losses (settlements and sales) so the spread paid on entry, which
        # mark-to-mid shows as an instant loss, cannot trip it; settled losses mean the model is wrong.
        day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        base = self.store.equity_baseline(self.mode, day_start) or equity
        realized = self.store.realized_since(self.mode, day_start)
        if realized < -base * self.cfg.risk.daily_loss_limit_frac:
            self.store.set("halt_day", today)
            self.store.error("risk", f"daily loss limit hit: realized {realized:.2f} today vs equity {base:.2f}")
            return True, "daily loss limit hit"
        return False, ""

    def enter_trades(self, active: list[EventSpec], preds: dict[str, Prediction], books: dict[str, Book]) -> None:
        equity, cash = self._equity_cash(books)
        stop, why = self.halted(equity)
        if stop:
            self.notes["trading"] = why
            return
        self.notes.pop("trading", None)
        exp_total, per_event, per_market, n_open = self.store.exposure(self.mode)
        cooldown = self.cfg.strategy.market_cooldown_minutes * 60
        live_cap = self.cfg.live.max_live_trade_usd if self.mode == "live" else None
        now = datetime.now(UTC)
        for ev in active:
            pred = preds.get(ev.event_id)
            if pred is None or not pred.reliable or not self.tradable_day(ev, now):
                continue
            opps, _ = find_opportunities(ev, pred, books, self.cfg.strategy)
            # outcomes already decided by observations first: near-riskless and gone within minutes
            for opp in sorted(opps, key=lambda o: (not o.locked, -o.edge)):
                if not opp.locked and not self.cfg.strategy.trade_model_edges:
                    continue  # only outcomes the official reports have already decided
                m = opp.market
                other = m.no_token if opp.outcome == "YES" else m.yes_token
                if self.store.open_position(self.mode, other) is not None:
                    continue  # never hold both sides of one bucket
                pos = self.store.open_position(self.mode, opp.token_id)
                if pos is not None and time.time() - float(pos["last_buy_ts"] or 0) < cooldown:
                    continue
                state = RiskState(equity, cash, exp_total, per_event.get(ev.event_id, 0.0), per_market.get(m.market_id, 0.0), n_open, False)
                budget, cap = risk_budget(state, self.cfg.risk, live_cap)
                usd = min(budget, kelly_stake(opp, equity, self.cfg.strategy))
                shares, notional, fee = plan_fill(opp.levels, usd, m.fee_rate, m.fee_exponent)
                if shares < m.min_size:
                    min_cost = m.min_size * (opp.levels[0][0] + 0.01)
                    if min_cost <= budget and sum(s for _, s in opp.levels) >= m.min_size:
                        usd = min_cost
                        shares, notional, fee = plan_fill(opp.levels, usd, m.fee_rate, m.fee_exponent)
                if shares < m.min_size or notional + fee < self.cfg.risk.min_order_usd:
                    continue
                fill = self.broker.buy(opp, notional + fee)
                if fill is None or fill.shares <= 0:
                    continue
                reason = ("LOCKED " if opp.locked else "") + f"model {opp.p_model:.3f} fair {opp.p_fair:.3f} vs ask {opp.best_price:.3f}"
                self.store.record_buy(
                    mode=self.mode, ev=ev, mkt=m, outcome=opp.outcome, token_id=opp.token_id, shares=fill.shares,
                    price=fill.avg_price, fee=fill.fee, p_model=opp.p_model, p_fair=opp.p_fair, edge=opp.edge,
                    reason=reason, order_id=fill.order_id, status=fill.status,
                )
                spent = fill.shares * fill.avg_price + fill.fee
                log.info("BUY %s %s %s %.2f @ %.3f (%s)", ev.title, m.bucket.label, opp.outcome, fill.shares, fill.avg_price, reason)
                cash -= spent
                exp_total += spent
                per_event[ev.event_id] = per_event.get(ev.event_id, 0.0) + spent
                per_market[m.market_id] = per_market.get(m.market_id, 0.0) + spent
                n_open += 1 if pos is None else 0
                # consume the book levels we just took so a second outcome in this cycle sees the remainder
                _consume(books.get(opp.token_id), fill.shares)

    def manage_exits(self, preds: dict[str, Prediction], books: dict[str, Book]) -> None:
        if self.store.get("paused", False):
            return
        for p in self.store.open_positions(self.mode):
            ev = self.events.get(p["event_id"])
            pred = preds.get(p["event_id"])
            if ev is None or pred is None or not pred.reliable:
                continue
            idx = next((i for i, m in enumerate(ev.markets) if m.market_id == p["market_id"]), None)
            if idx is None:
                continue
            m = ev.markets[idx]
            if not m.accepting_orders or m.closed:
                continue
            p_yes = float(pred.probs[idx])
            mid = market_mid(books.get(m.yes_token), self.cfg.strategy)
            fy = fair_yes(p_yes, mid, self.cfg.strategy)
            is_yes = p["outcome"] == "YES"
            p_model_out = p_yes if is_yes else 1 - p_yes
            p_fair_out = None if fy is None else (fy if is_yes else 1 - fy)
            li = pred.locked_index
            yes_locked = li == idx
            no_locked = pred.dead[idx] or (li is not None and li != idx)
            locked_win = yes_locked if is_yes else no_locked
            locked_lose = no_locked if is_yes else yes_locked
            book = books.get(p["token_id"])
            dec = evaluate_exit(p["outcome"], p_model_out, p_fair_out, locked_win, locked_lose, book, m.fee_rate, m.fee_exponent, self.cfg.strategy)
            if not dec.sell or book is None:
                continue
            fill = self.broker.sell(p["token_id"], float(p["shares"]), dec.min_price, book, m.fee_rate, m.fee_exponent)
            if fill is None:
                continue
            pnl = self.store.record_sell(mode=self.mode, position_id=int(p["id"]), shares=fill.shares, price=fill.avg_price,
                                         fee=fill.fee, reason=dec.reason, p_model=p_model_out, p_fair=p_fair_out, order_id=fill.order_id)
            log.info("SELL %s %s %s %.2f @ %.3f pnl %.2f (%s)", ev.title, m.bucket.label, p["outcome"], fill.shares, fill.avg_price, pnl, dec.reason)

    # ------------------------------------------------------------------ settlement
    def settle(self, now: datetime, preds: dict[str, Prediction]) -> None:
        positions = self.store.open_positions(self.mode)
        by_event: dict[str, list] = {}
        for p in positions:
            by_event.setdefault(p["event_id"], []).append(p)
        # also resolve events we predicted but did not trade (for calibration stats)
        rows = self.store.con.execute(
            "SELECT event_id FROM events WHERE status='open' AND day <= ? ORDER BY day DESC LIMIT 60",
            ((now - timedelta(days=1)).date().isoformat(),),
        ).fetchall()
        candidates = list(by_event) + [r["event_id"] for r in rows if r["event_id"] not in by_event]
        checked = 0
        for eid in candidates:
            if time.time() - self.resolve_check_ts.get(eid, 0) < 600 or checked >= 25:
                continue
            ev_local = self.events.get(eid)
            if eid in by_event and ev_local is not None:
                pred = preds.get(eid)
                if pred is None or not pred.day_complete:
                    # cannot be resolved before the day is over; skip the API call
                    st = self.stations.get(ev_local.station)
                    if st and st.tz and now < local_day_bounds(ev_local.day, st.tz)[1]:
                        continue
            self.resolve_check_ts[eid] = time.time()
            checked += 1
            try:
                ev = self.pm.get_event(eid)
            except RuleError as exc:
                self.store.error("settle", f"{eid}: {exc}")
                continue
            except Exception as exc:  # noqa: BLE001
                self.store.error("settle", f"{eid}: {exc!r}")
                continue
            self.events[eid] = ev
            if not all(m.closed and m.yes_price_final is not None for m in ev.markets):
                continue
            wi = ev.winner_index()
            self.store.set_event_result(eid, wi, ev.markets[wi].bucket.label if wi is not None else None)
            self._record_observed(ev)
            final = {m.market_id: m for m in ev.markets}
            for p in by_event.get(eid, []):
                m = final.get(p["market_id"])
                if m is None or m.yes_price_final is None:
                    continue
                payout = m.yes_price_final if p["outcome"] == "YES" else 1.0 - m.yes_price_final
                pnl = self.store.record_settlement(mode=self.mode, position_id=int(p["id"]), payout_per_share=payout)
                log.info("SETTLED %s %s %s payout %.2f pnl %.2f", ev.title, p["label"], p["outcome"], payout, pnl)
                if self.mode == "live" and payout > 0:
                    redeemed = bool(self.cfg.live.auto_redeem and m.condition_id and self.broker.redeem(m.condition_id))
                    if not redeemed:
                        pending = self.store.get("unredeemed", {})
                        pending[p["token_id"]] = {"shares": float(p["shares"]), "payout": payout, "label": p["label"],
                                                  "condition_id": m.condition_id}
                        self.store.set("unredeemed", pending)
                        self.unredeemed_usd += float(p["shares"]) * payout

    def _record_observed(self, ev: EventSpec) -> None:
        """Our own METAR-derived official value for a finished day (feeds calibration)."""
        st = self.stations.get(ev.station)
        if st is None or st.tz is None or ev.station not in self.obs:
            return
        dob = day_observations([o for o in self.obs[ev.station] if o.routine], ev.day, st.tz, ev.kind)
        if dob.extreme is None or dob.suspect:
            return
        value = tenths_to_unit(dob.extreme, ev.unit)
        self.store.set_event_observed(ev.event_id, value, bucket_index(ev.buckets, value))

    def mark_and_snapshot(self, preds: dict[str, Prediction], books: dict[str, Book]) -> None:
        marks = {}
        value = self.unredeemed_usd
        for p in self.store.open_positions(self.mode):
            book = books.get(p["token_id"])
            mark = _mark(book)
            if mark is None:
                mark = p["last_mark"] if p["last_mark"] is not None else float(p["cost"]) / max(float(p["shares"]), 1e-9)
            fair = None
            prov = None
            ev = self.events.get(p["event_id"])
            pred = preds.get(p["event_id"])
            if ev is not None and pred is not None:
                idx = next((i for i, m in enumerate(ev.markets) if m.market_id == p["market_id"]), None)
                if idx is not None:
                    py = float(pred.probs[idx])
                    fair = py if p["outcome"] == "YES" else 1 - py
                    if pred.day_complete and pred.final_index is not None:
                        win = (pred.final_index == idx) == (p["outcome"] == "YES")
                        prov = "W" if win else "L"
            marks[int(p["id"])] = (mark, fair, prov)
            value += float(p["shares"]) * mark
        self.store.update_marks(marks)
        cash = self._cash()
        exposure, *_ = self.store.exposure(self.mode)
        self.store.snapshot_equity(self.mode, cash, value, exposure)

    def reconcile_live(self) -> None:
        for p in self.store.open_positions("live"):
            try:
                bal = self.broker.token_balance(p["token_id"])
            except Exception as exc:  # noqa: BLE001
                self.store.error("reconcile", repr(exc))
                continue
            if abs(bal - float(p["shares"])) > 0.01:
                self.store.error("reconcile", f"{p['label']} {p['outcome']}: db {p['shares']:.2f} vs chain {bal:.2f}; using chain")
                self.store.con.execute("UPDATE positions SET shares=? WHERE id=?", (bal, p["id"]))
                self.store.con.commit()


def _mark(book: Book | None) -> float | None:
    if book is None:
        return None
    mid = book.mid()
    if mid is not None:
        return mid
    return book.best_bid


def _consume(book: Book | None, shares: float) -> None:
    if book is None:
        return
    remaining = shares
    new_asks = []
    for price, size in book.asks:
        if remaining <= 0:
            new_asks.append((price, size))
            continue
        take = min(size, remaining)
        remaining -= take
        if size - take > 1e-9:
            new_asks.append((price, size - take))
    book.asks = new_asks
