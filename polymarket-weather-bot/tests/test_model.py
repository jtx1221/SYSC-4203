from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from wxbot.config import ModelConfig
from wxbot.forecast import ForecastSet, Series, parse_response
from wxbot.metar import parse_metar_text
from wxbot.model import StationClimate, estimate_climate, predict
from wxbot.rules import Bucket

TZ = ZoneInfo("America/New_York")
DAY = date(2026, 12, 15)


def metar(stamp: str, tenths: int) -> str:
    """A consistent routine METAR (body temperature agrees with the T-group)."""
    whole = (tenths + 5) // 10
    body = f"{'M' if whole < 0 else ''}{abs(whole):02d}/M05"
    sign = "1" if tenths < 0 else "0"
    return f"METAR KLGA {stamp} 17005KT 10SM {body} A2953 RMK AO2 T{sign}{abs(tenths):03d}1050"


def buckets_f():
    out = [Bucket(None, 49, "49 or below")]
    for lo in range(50, 68, 2):
        out.append(Bucket(lo, lo + 1, f"{lo}-{lo + 1}"))
    out.append(Bucket(68, None, "68 or higher"))
    return out


def diurnal_series(peak_c: float, trough_c: float, start: datetime, hours: int = 96, name="det:m", system="ecmwf_ifs025", kind="det"):
    times = np.array([int((start + timedelta(hours=h)).timestamp()) for h in range(hours)], dtype=np.int64)
    temps = []
    for t in times:
        lh = datetime.fromtimestamp(int(t), UTC).astimezone(TZ).hour
        # cosine diurnal cycle, max at 15:00 local, min at 03:00 local
        temps.append(trough_c + (peak_c - trough_c) * 0.5 * (1 - np.cos((lh - 3) / 12 * np.pi)))
    return Series(name, system, kind, times, np.array(temps, dtype=float))


def climate(precision="tenths", sigma=0.9):
    return StationClimate(precision, frozenset(range(24)), {}, {"high": sigma, "low": sigma}, {"high": 0, "low": 0})


def fset(series):
    return ForecastSet(datetime.now(UTC), "America/New_York", series)


def cfg():
    c = ModelConfig()
    c.mc_samples = 40000
    return c


def test_future_day_distribution_centered_on_forecast():
    start = datetime(2026, 12, 14, 0, tzinfo=UTC)
    # 8 models all forecasting a 15.0C (59F) high
    series = [diurnal_series(15.0, 5.0, start, name=f"det:m{i}", system=f"m{i}") for i in range(8)]
    now = datetime(2026, 12, 14, 18, tzinfo=UTC)
    p = predict(kind="high", unit="F", buckets=buckets_f(), day=DAY, tz=TZ, now=now, obs=[], det=fset(series), ens=None,
                climate=climate(), cfg=cfg(), seed=1)
    assert p.reliable
    assert p.probs.sum() == pytest.approx(1.0)
    assert 58.0 < p.mean < 60.0
    # the bucket containing 59F is the most likely
    assert int(np.argmax(p.probs)) == 5  # 58-59
    assert all(x >= cfg().prob_floor * 0.99 for x in p.probs)


def test_observed_max_rules_out_lower_buckets():
    start = datetime(2026, 12, 14, 0, tzinfo=UTC)
    series = [diurnal_series(15.0, 5.0, start, name=f"det:m{i}", system=f"m{i}") for i in range(6)]
    # 16:51 local (21:51Z) obs of 17.2C = 62.96F -> 63F; that is above the forecast
    text = "\n".join(metar(f"15{h:02d}51Z", v) for h, v in [(12, 100), (14, 120), (16, 150), (18, 165), (20, 170), (21, 172)])
    now = datetime(2026, 12, 15, 22, 0, tzinfo=UTC)
    obs = parse_metar_text(text, now)
    p = predict(kind="high", unit="F", buckets=buckets_f(), day=DAY, tz=TZ, now=now, obs=obs, det=fset(series), ens=None,
                climate=climate(), cfg=cfg(), seed=2)
    assert p.obs_value == 63
    b = buckets_f()
    for i, bk in enumerate(b):
        if bk.hi is not None and bk.hi < 63:
            assert p.dead[i] and p.probs[i] == 0.0
    # evening, past the peak: the 62-63 bucket should dominate
    assert p.probs[7] > 0.8


def test_day_complete_is_one_hot():
    start = datetime(2026, 12, 14, 0, tzinfo=UTC)
    series = [diurnal_series(15.0, 5.0, start, name=f"det:m{i}", system=f"m{i}") for i in range(6)]
    text = "\n".join([
        "METAR KLGA 151951Z 17005KT 10SM 18/16 A2953 RMK T01830156",
        "METAR KLGA 160551Z 17005KT 10SM 05/02 A2953 RMK T00500020",  # first report of the next local day
    ])
    now = datetime(2026, 12, 16, 6, 0, tzinfo=UTC)
    p = predict(kind="high", unit="F", buckets=buckets_f(), day=DAY, tz=TZ, now=now, obs=parse_metar_text(text, now),
                det=fset(series), ens=None, climate=climate(), cfg=cfg())
    assert p.day_complete and p.final_index is not None
    assert p.probs[p.final_index] == 1.0  # 18.3C -> 64.94F -> 65F -> "64-65"
    assert buckets_f()[p.final_index].label == "64-65"


def test_low_market_and_whole_degree_station():
    start = datetime(2026, 12, 14, 0, tzinfo=UTC)
    series = [diurnal_series(10.0, 2.0, start, name=f"det:m{i}", system=f"m{i}") for i in range(6)]
    buckets = [Bucket(None, -1, "-1 or below")] + [Bucket(v, v, str(v)) for v in range(0, 9)] + [Bucket(9, None, "9+")]
    now = datetime(2026, 12, 14, 18, tzinfo=UTC)
    p = predict(kind="low", unit="C", buckets=buckets, day=DAY, tz=TZ, now=now, obs=[], det=fset(series), ens=None,
                climate=climate("whole"), cfg=cfg(), seed=3)
    assert p.probs.sum() == pytest.approx(1.0)
    assert 1.0 < p.mean < 3.0


def test_bias_is_applied():
    start = datetime(2026, 12, 14, 0, tzinfo=UTC)
    series = [diurnal_series(15.0, 5.0, start, name=f"det:m{i}", system=f"m{i}") for i in range(6)]
    clim = climate()
    for i in range(6):
        clim.bias[("high", f"m{i}")] = 2.0  # models run 2C too cold
    now = datetime(2026, 12, 14, 18, tzinfo=UTC)
    p = predict(kind="high", unit="F", buckets=buckets_f(), day=DAY, tz=TZ, now=now, obs=[], det=fset(series), ens=None,
                climate=clim, cfg=cfg(), seed=4)
    assert 61.5 < p.mean < 63.5  # 17C = 62.6F


def test_too_few_series_is_unreliable():
    start = datetime(2026, 12, 14, 0, tzinfo=UTC)
    now = datetime(2026, 12, 14, 18, tzinfo=UTC)
    p = predict(kind="high", unit="F", buckets=buckets_f(), day=DAY, tz=TZ, now=now, obs=[],
                det=fset([diurnal_series(15.0, 5.0, start)]), ens=None, climate=climate(), cfg=cfg())
    assert not p.reliable


def test_estimate_climate_recovers_bias():
    start = datetime(2026, 12, 3, 0, tzinfo=UTC)
    series = [diurnal_series(10.0, 2.0, start, hours=24 * 14, name="det:a", system="a")]
    lines = []
    for d in range(4, 15):
        for h in range(24):
            t = datetime(2026, 12, d, h, 51, tzinfo=UTC)
            lh = t.astimezone(TZ).hour + 1
            v = 2.0 + 8.0 * 0.5 * (1 - np.cos((lh - 3) / 12 * np.pi)) + 1.5  # station 1.5C warmer
            tenths = int(round(v * 10))
            lines.append(metar(f"{d:02d}{h:02d}51Z", tenths))
    now = datetime(2026, 12, 15, 12, tzinfo=UTC)
    obs = parse_metar_text("\n".join(lines), now)
    clim = estimate_climate(obs, fset(series), TZ, date(2026, 12, 15), cfg())
    assert clim.precision == "tenths"
    # shrunk toward zero by bias_shrink pseudo-days, but clearly positive
    assert 1.0 < clim.bias[("high", "a")] < 1.6
    assert clim.days_used["high"] >= 8


def test_parse_open_meteo_ensemble_keys():
    data = {
        "timezone": "America/New_York",
        "hourly_units": {"time": "unixtime", "temperature_2m_ecmwf_ifs025": "°C", "temperature_2m_member01_ecmwf_ifs025": "°C",
                         "temperature_2m_gfs025": "°C"},
        "hourly": {"time": [0, 3600], "temperature_2m_ecmwf_ifs025": [1.0, 2.0],
                   "temperature_2m_member01_ecmwf_ifs025": [1.5, None], "temperature_2m_gfs025": [None, None]},
    }
    fs = parse_response(data, ["ecmwf_ifs025", "gfs025"], "ens")
    names = sorted(s.name for s in fs.series)
    assert names == ["ens:ecmwf_ifs025:m00", "ens:ecmwf_ifs025:m01"]  # all-null gfs dropped
    single = parse_response({"hourly": {"time": [0], "temperature_2m": [3.0]}, "hourly_units": {}}, ["gfs_seamless"], "det")
    assert single.series[0].system == "gfs_seamless"
