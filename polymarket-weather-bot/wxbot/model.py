"""Probability engine: P(each temperature bucket) for one station-day.

Method
------
1. Station climate (from the last ~10 days of METARs vs the same models):
   * per-model bias of the daily extreme (obs - model), shrunk toward 0;
   * station noise ``sigma0`` (RMS error of the bias-corrected model mean);
   * which local hours the station actually reports (some airports close at
     night, so a "lowest temperature" can only come from reported hours);
   * reporting precision (tenths via T-group, or whole degrees).
2. For every forecast series (ensemble members + deterministic models):
   bias-correct, nudge the next few hours toward the latest observation
   (decaying with ``anchor_tau_hours``), and take the extreme over the hours
   of the local day that are not yet observed.
3. Monte Carlo: sample a series by weight, add Gaussian error whose size grows
   with lead time (minus the spread the ensemble already carries), combine with
   the observed extreme so far (max/min), quantise like the station reports,
   apply the official rounding, and count bucket hits.
4. Buckets ruled out by observations get exactly 0; every other bucket gets a
   small probability floor (models are never perfectly sure).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo

import numpy as np

from .config import ModelConfig
from .forecast import ForecastSet, Series
from .metar import DayObs, Obs, day_observations, local_day_bounds
from .rules import Bucket, bucket_index, tenths_to_unit

ENS_TO_DET = {
    "ecmwf_ifs025": "ecmwf_ifs025",
    "gfs025": "gfs_seamless",
    "icon_seamless": "icon_seamless",
    "gem_global": "gem_seamless",
}
SIGMA0_PRIOR = 0.9
ANCHORED_SIGMA0 = 0.35


@dataclass
class StationClimate:
    precision: str  # "tenths" | "whole"
    report_hours: frozenset[int]  # local clock hours (0-23) with routine reports
    bias: dict[tuple[str, str], float]  # (kind, det_system) -> °C
    sigma0: dict[str, float]  # kind -> °C
    days_used: dict[str, int]


def _hour_of(t: datetime, tz: tzinfo) -> int:
    return (t + timedelta(minutes=30)).astimezone(tz).hour


def estimate_climate(obs: list[Obs], det: ForecastSet | None, tz: tzinfo, today: date, cfg: ModelConfig) -> StationClimate:
    routine = [o for o in obs if o.routine and o.tenths is not None]
    precision = "tenths" if routine and sum(o.has_tgroup for o in routine) >= 0.5 * len(routine) else "whole"

    past_days = [today - timedelta(days=k) for k in range(1, cfg.bias_days + 1)]
    hour_counts = [0] * 24
    days_with_obs = 0
    for d in past_days:
        start, end = local_day_bounds(d, tz)
        hours = {_hour_of(o.time, tz) for o in routine if start <= o.time < end}
        if hours:
            days_with_obs += 1
            for h in hours:
                hour_counts[h] += 1
    if days_with_obs >= 2:
        report_hours = frozenset(h for h in range(24) if hour_counts[h] >= 0.5 * days_with_obs)
    else:
        report_hours = frozenset(range(24))
    if len(report_hours) < 6:
        report_hours = frozenset(range(24))

    bias: dict[tuple[str, str], float] = {}
    sigma0: dict[str, float] = {}
    days_used: dict[str, int] = {}
    for kind in ("high", "low"):
        pick = np.nanmax if kind == "high" else np.nanmin
        residuals: dict[str, list[float]] = {}
        per_day: list[tuple[float, dict[str, float]]] = []
        for d in past_days:
            dob = day_observations(routine, d, tz, kind)
            if dob.extreme is None or dob.suspect:
                continue
            covered = {_hour_of(t, tz) for t, _ in dob.readings}
            if len(covered & report_hours) < 0.6 * len(report_hours):
                continue
            o = dob.extreme / 10.0
            start, end = local_day_bounds(d, tz)
            model_ext: dict[str, float] = {}
            for s in (det.series if det else []):
                mask = _day_mask(s.times, start, end, report_hours, tz)
                vals = s.temps[mask]
                if vals.size and not np.all(np.isnan(vals)):
                    model_ext[s.system] = float(pick(vals))
                    residuals.setdefault(s.system, []).append(o - model_ext[s.system])
            if model_ext:
                per_day.append((o, model_ext))
        for system, res in residuals.items():
            bias[(kind, system)] = float(sum(res) / (len(res) + cfg.bias_shrink))
        errs = []
        for o, model_ext in per_day:
            corrected = [v + bias.get((kind, sys), 0.0) for sys, v in model_ext.items()]
            errs.append(o - float(np.mean(corrected)))
        k = 3.0
        s0 = math.sqrt((sum(e * e for e in errs) + k * SIGMA0_PRIOR**2) / (len(errs) + k))
        sigma0[kind] = min(max(s0, cfg.sigma0_min), cfg.sigma0_max)
        days_used[kind] = len(per_day)
    return StationClimate(precision, report_hours, bias, sigma0, days_used)


def _day_mask(times: np.ndarray, start: datetime, end: datetime, report_hours: frozenset[int], tz: tzinfo) -> np.ndarray:
    t0, t1 = start.timestamp(), end.timestamp()
    mask = (times >= t0) & (times < t1)
    if len(report_hours) < 24 and mask.any():
        idx = np.nonzero(mask)[0]
        for i in idx:
            if datetime.fromtimestamp(int(times[i]), UTC).astimezone(tz).hour not in report_hours:
                mask[i] = False
    return mask


@dataclass
class Prediction:
    probs: np.ndarray
    mean: float  # expected official value (market unit)
    sd: float
    obs_value: int | None  # official value of the observed extreme so far
    dead: list[bool]  # bucket impossible given observations
    final_index: int | None  # set when the day is over: the decided bucket
    day_complete: bool
    reliable: bool  # False -> do not trade this event
    n_series: int
    lead_hours: float
    sigma: float  # typical forecast error used (°C)
    source: str
    notes: list[str] = field(default_factory=list)

    @property
    def locked_index(self) -> int | None:
        """Bucket that must win: the day is decided, or observations have ruled out every other bucket
        (e.g. a high already inside "X or higher" - it can only go up)."""
        if self.final_index is not None:
            return self.final_index
        alive = [i for i, d in enumerate(self.dead) if not d]
        return alive[0] if len(alive) == 1 else None


def _weights(series: list[Series], has_ens: bool, cfg: ModelConfig) -> np.ndarray:
    w = np.zeros(len(series))
    det_idx = [i for i, s in enumerate(series) if s.kind == "det"]
    ens_idx = [i for i, s in enumerate(series) if s.kind == "ens"]
    det_share = (1.0 - cfg.ensemble_share) if (has_ens and ens_idx) else 1.0
    if det_idx:
        for i in det_idx:
            w[i] = det_share / len(det_idx)
    if ens_idx:
        systems: dict[str, list[int]] = {}
        for i in ens_idx:
            systems.setdefault(series[i].system, []).append(i)
        sw = {s: cfg.ensemble_weights.get(s, 0.1) for s in systems}
        tot = sum(sw.values())
        ens_share = 1.0 - det_share if det_idx else 1.0
        for s, idxs in systems.items():
            for i in idxs:
                w[i] = ens_share * sw[s] / tot / len(idxs)
    total = w.sum()
    return w / total if total > 0 else w


def predict(
    *,
    kind: str,
    unit: str,
    buckets: list[Bucket],
    day: date,
    tz: tzinfo,
    now: datetime,
    obs: list[Obs],
    det: ForecastSet | None,
    ens: ForecastSet | None,
    climate: StationClimate,
    cfg: ModelConfig,
    calib_mult: float = 1.0,
    seed: int = 0,
) -> Prediction:
    start, end = local_day_bounds(day, tz)
    routine = [o for o in obs if o.routine and o.tenths is not None]
    dob: DayObs = day_observations(routine, day, tz, kind)
    notes: list[str] = []
    reliable = True
    if dob.conflict:
        notes.append("conflicting duplicate reports")
        reliable = False
    if dob.outlier:
        notes.append("observed extreme looks like an outlier")
        reliable = False
    if dob.corrupt:
        notes.append("a report's T-group and body temperature disagree (corrupted report)")
        reliable = False

    obs_value = tenths_to_unit(dob.extreme, unit) if dob.extreme is not None else None
    dead = [False] * len(buckets)
    if obs_value is not None:
        for i, b in enumerate(buckets):
            if kind == "high" and b.hi is not None and b.hi < obs_value:
                dead[i] = True
            if kind == "low" and b.lo is not None and b.lo > obs_value:
                dead[i] = True

    latest = max(routine, key=lambda o: o.time) if routine else None
    after_end = latest is not None and latest.time >= end
    day_complete = now >= end and (after_end or now >= end + timedelta(minutes=90))
    if day_complete:
        if dob.extreme is None:
            notes.append("day over but no observations")
            probs = np.full(len(buckets), 1.0 / len(buckets))
            return Prediction(probs, float("nan"), float("nan"), None, dead, None, True, False, 0, 0.0, 0.0, "none", notes)
        fi = bucket_index(buckets, obs_value)
        probs = np.zeros(len(buckets))
        probs[fi] = 1.0
        return Prediction(probs, float(obs_value), 0.0, obs_value, dead, fi, True, reliable, 0, 0.0, 0.0, "observed", notes)

    series: list[Series] = []
    if det:
        series += det.series
    if ens and cfg.use_ensemble:
        series += ens.series
    has_ens = any(s.kind == "ens" for s in series)

    cutoff = dob.last_time.timestamp() if dob.last_time else start.timestamp() - 1
    anchor = latest if (latest and now - latest.time <= timedelta(hours=3)) else None

    R: list[float] = []
    H: list[float] = []
    keep: list[Series] = []
    mask_cache: dict[tuple[int, int, int], np.ndarray] = {}
    for s in series:
        key = (int(s.times[0]), int(s.times[-1]), len(s.times))
        if key not in mask_cache:
            mask_cache[key] = _day_mask(s.times, start, end, climate.report_hours, tz)
        mask_day = mask_cache[key]
        rem = mask_day & (s.times > cutoff)
        if not rem.any():
            continue
        b = climate.bias.get((kind, ENS_TO_DET.get(s.system, s.system)))
        if b is None:
            vals = [v for (k, _), v in climate.bias.items() if k == kind]
            b = float(np.mean(vals)) if vals else 0.0
        t = s.times[rem].astype(np.float64)
        v = s.temps[rem] + b
        if anchor is not None:
            ok = ~np.isnan(s.temps)
            if ok.sum() >= 2:
                m_at = float(np.interp(anchor.time.timestamp(), s.times[ok].astype(np.float64), s.temps[ok])) + b
                delta = max(-6.0, min(6.0, anchor.tenths / 10.0 - m_at))
                dt_h = np.maximum(0.0, (t - anchor.time.timestamp()) / 3600.0)
                v = v + delta * np.exp(-dt_h / cfg.anchor_tau_hours)
        if np.all(np.isnan(v)):
            continue
        j = int(np.nanargmax(v) if kind == "high" else np.nanargmin(v))
        R.append(float(v[j]))
        H.append(max(0.0, (t[j] - now.timestamp()) / 3600.0))
        keep.append(s)

    if not keep:
        if dob.extreme is not None and now >= start:
            # No unobserved hours left that the station reports: observed extreme stands.
            fi = bucket_index(buckets, obs_value)
            probs = np.zeros(len(buckets))
            probs[fi] = 1.0
            notes.append("no remaining reporting hours")
            return Prediction(probs, float(obs_value), 0.0, obs_value, dead, None, False, reliable, 0, 0.0, 0.0, "observed", notes)
        notes.append("no forecast data")
        probs = np.full(len(buckets), 1.0 / len(buckets))
        return Prediction(probs, float("nan"), float("nan"), obs_value, dead, None, False, False, 0, 0.0, 0.0, "none", notes)

    Rv = np.asarray(R)
    Hv = np.asarray(H)
    w = _weights(keep, has_ens, cfg)
    mean_r = float(np.sum(w * Rv))
    spread = float(math.sqrt(max(0.0, np.sum(w * (Rv - mean_r) ** 2))))
    s0 = climate.sigma0.get(kind, SIGMA0_PRIOR)
    sig_tot = np.sqrt(s0**2 + cfg.sigma_growth * Hv)
    if anchor is not None:
        sig_tot = np.minimum(sig_tot, np.sqrt(ANCHORED_SIGMA0**2 + cfg.sigma_growth * Hv))
    sig_tot = sig_tot * calib_mult
    sig_k = np.sqrt(np.maximum(sig_tot**2 - spread**2, cfg.sigma_floor**2))

    rng = np.random.default_rng(seed)
    n = cfg.mc_samples
    idx = rng.choice(len(Rv), size=n, p=w)
    x = Rv[idx] + sig_k[idx] * rng.standard_normal(n)
    if dob.extreme is not None:
        o = dob.extreme / 10.0
        x = np.maximum(x, o) if kind == "high" else np.minimum(x, o)
    if climate.precision == "tenths":
        tenths = np.rint(x * 10.0).astype(np.int64)
    else:
        tenths = (np.floor(x + 0.5) * 10.0).astype(np.int64)
    if dob.extreme is not None:  # exact observed value, no float noise
        tenths = np.maximum(tenths, dob.extreme) if kind == "high" else np.minimum(tenths, dob.extreme)
    if unit == "C":
        vals = (tenths + 5) // 10
    else:
        vals = (9 * tenths + 1625) // 50
    lows = np.asarray([b.lo for b in buckets[1:]], dtype=np.int64)
    bidx = np.searchsorted(lows, vals, side="right")
    probs = np.bincount(bidx, minlength=len(buckets)).astype(np.float64) / n

    alive = [i for i in range(len(buckets)) if not dead[i]]
    eps = cfg.prob_floor
    if alive and eps * len(alive) < 0.5:
        for i in range(len(buckets)):
            probs[i] = 0.0 if dead[i] else probs[i] * (1 - eps * len(alive)) + eps
        probs = probs / probs.sum()

    lead = float(np.sum(w * Hv))
    source = "ensemble+det" if has_ens else "det"
    if len(keep) < cfg.min_members:
        notes.append(f"only {len(keep)} forecast series")
        reliable = False
    return Prediction(
        probs=probs,
        mean=float(vals.mean()),
        sd=float(vals.std()),
        obs_value=obs_value,
        dead=dead,
        final_index=None,
        day_complete=False,
        reliable=reliable,
        n_series=len(keep),
        lead_hours=lead,
        sigma=float(np.sum(w * sig_tot)),
        source=source,
        notes=notes,
    )
