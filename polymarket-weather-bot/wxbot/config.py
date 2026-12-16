"""Configuration.

Defaults live here. Override any of them in ``config.toml`` (see
``config.example.toml``). Secrets are read only from environment variables.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

LIVE_CONFIRM_PHRASE = "I UNDERSTAND THIS TRADES REAL MONEY"


@dataclass
class BotConfig:
    mode: str = "paper"                      # "paper" or "live"
    db_path: str = "data/wxbot.db"
    log_path: str = "data/wxbot.log"
    cycle_seconds: int = 120                 # main loop period
    fast_poll_seconds: int = 20              # between cycles, check for new airport reports this often (0 = off)
    discovery_minutes: int = 10              # how often to re-list markets
    paper_starting_cash: float = 1000.0
    kinds: list[str] = field(default_factory=lambda: ["high", "low"])
    max_days_ahead: int = 1                  # 0 = only the station's today, 1 = today+tomorrow
    city_blocklist: list[str] = field(default_factory=list)


@dataclass
class ModelConfig:
    deterministic_models: list[str] = field(default_factory=lambda: [
        "ecmwf_ifs025", "gfs_seamless", "icon_seamless", "gem_seamless",
        "jma_seamless", "meteofrance_seamless", "ukmo_seamless",
    ])
    ensemble_models: list[str] = field(default_factory=lambda: [
        "ecmwf_ifs025", "gfs025", "icon_seamless", "gem_global",
    ])
    # Relative weight of each ensemble system (members share their system's weight).
    ensemble_weights: dict[str, float] = field(default_factory=lambda: {
        "ecmwf_ifs025": 0.40, "gfs025": 0.20, "icon_seamless": 0.25, "gem_global": 0.15,
    })
    use_ensemble: bool = True
    ensemble_share: float = 0.65             # mixture weight of ensemble vs deterministic models
    deterministic_refresh_minutes: int = 60
    ensemble_refresh_minutes: int = 180
    max_forecast_age_hours: float = 8.0      # never trade on older forecasts
    bias_days: int = 10                      # history window for station bias
    bias_shrink: float = 2.0                 # pseudo-days pulling bias toward 0
    sigma0_min: float = 0.45                 # °C, floor for station noise
    sigma0_max: float = 1.6
    sigma_growth: float = 0.10               # °C^2 per hour of lead time
    sigma_floor: float = 0.45                # min kernel sd (°C)
    anchor_tau_hours: float = 6.0            # decay of "latest obs minus model" correction
    mc_samples: int = 40000
    prob_floor: float = 0.004                # min prob for buckets not ruled out by observations
    learn_calibration: bool = True
    min_members: int = 4


@dataclass
class StrategyConfig:
    trade_model_edges: bool = False          # False = trade only outcomes official reports have already decided
                                             #     ("locked"); the model's own forecasts are still priced and scored.
                                             #     The backtest on real prices found the market more accurate than the model.
    model_weight: float = 0.30               # blend: p = w*model + (1-w)*market_mid (starting value; backtest best 0.0-0.3)
    learn_blend: bool = True                 # re-fit model_weight from resolved events (model vs market Brier)
    blend_prior_events: float = 60.0         # pseudo-events holding the weight at model_weight until data accrues
    min_edge: float = 0.05                   # min (prob - price - fee) per share
    min_roi: float = 0.10                    # min edge / price
    min_price: float = 0.03                  # never buy below this (tail risk) unless locked
    max_price: float = 0.95                  # never buy above this unless locked
    max_spread_for_blend: float = 0.12       # ignore market mid when spread is wider
    max_walk: float = 0.03                   # never pay more than best ask + this (thin books: deeper asks are often informed)
    trade_days_ahead: int = 0                # 0 = trade only markets for the station's local today (tomorrow's are priced, not
                                             #     traded: the backtest found the market beats the model the evening before)
    locked_min_edge: float = 0.01            # outcomes already decided by observations
    locked_max_price: float = 0.995
    exit_enabled: bool = True
    exit_edge: float = 0.06                  # sell if bid exceeds fair value by this much
    kelly_fraction: float = 0.25
    market_cooldown_minutes: int = 20
    min_hours_before_day_end_for_forecast_trades: float = 0.0


@dataclass
class RiskConfig:
    max_trade_usd: float = 20.0
    max_trade_frac: float = 0.02             # of equity
    max_market_usd: float = 40.0             # total cost basis in one bucket
    max_event_frac: float = 0.05             # of equity, across buckets of one event
    max_total_exposure_frac: float = 0.50    # of equity, all open positions
    daily_loss_limit_frac: float = 0.08      # halt new trades for the UTC day once realized losses today exceed this
    max_open_positions: int = 80
    min_order_usd: float = 1.0


@dataclass
class LiveConfig:
    confirm: str = ""                        # must equal LIVE_CONFIRM_PHRASE to trade live
    auto_redeem: bool = False
    max_live_trade_usd: float = 10.0         # extra hard cap in live mode


@dataclass
class DashboardConfig:
    host: str = "127.0.0.1"
    port: int = 8050


@dataclass
class Config:
    bot: BotConfig = field(default_factory=BotConfig)
    model: ModelConfig = field(default_factory=ModelConfig)
    strategy: StrategyConfig = field(default_factory=StrategyConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    live: LiveConfig = field(default_factory=LiveConfig)
    dashboard: DashboardConfig = field(default_factory=DashboardConfig)

    # secrets (environment only)
    @property
    def private_key(self) -> str | None:
        return os.environ.get("POLYMARKET_PRIVATE_KEY") or None

    @property
    def wallet(self) -> str | None:
        return os.environ.get("POLYMARKET_WALLET") or None

    @property
    def open_meteo_key(self) -> str | None:
        return os.environ.get("OPEN_METEO_API_KEY") or None


def _apply(section: Any, values: dict[str, Any], path: str) -> None:
    known = {f.name: f for f in fields(section)}
    for key, value in values.items():
        if key not in known:
            raise ValueError(f"Unknown config key: {path}.{key}")
        current = getattr(section, key)
        if is_dataclass(current):
            if not isinstance(value, dict):
                raise ValueError(f"{path}.{key} must be a table")
            _apply(current, value, f"{path}.{key}")
            continue
        if isinstance(current, bool) and not isinstance(value, bool):
            raise ValueError(f"{path}.{key} must be true/false")
        if isinstance(current, (int, float)) and not isinstance(current, bool):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{path}.{key} must be a number")
            value = type(current)(value) if isinstance(current, float) else value
        setattr(section, key, value)


def validate(cfg: Config) -> None:
    if cfg.bot.mode not in ("paper", "live"):
        raise ValueError("bot.mode must be 'paper' or 'live'")
    for k in cfg.bot.kinds:
        if k not in ("high", "low"):
            raise ValueError("bot.kinds may only contain 'high' and 'low'")
    s = cfg.strategy
    if not 0.0 <= s.model_weight <= 1.0:
        raise ValueError("strategy.model_weight must be in [0, 1]")
    if not 0 < s.min_price < s.max_price < 1:
        raise ValueError("need 0 < min_price < max_price < 1")
    if not 0 < s.locked_max_price < 1:
        raise ValueError("locked_max_price must be in (0, 1)")
    if not 0 < s.kelly_fraction <= 1:
        raise ValueError("kelly_fraction must be in (0, 1]")
    r = cfg.risk
    for name in ("max_trade_frac", "max_event_frac", "max_total_exposure_frac", "daily_loss_limit_frac"):
        v = getattr(r, name)
        if not 0 < v <= 1:
            raise ValueError(f"risk.{name} must be in (0, 1]")
    if cfg.model.mc_samples < 5000:
        raise ValueError("model.mc_samples should be >= 5000")


def load_config(path: str | os.PathLike[str] | None = None) -> Config:
    cfg = Config()
    p = Path(path) if path else Path("config.toml")
    if p.exists():
        with p.open("rb") as fh:
            data = tomllib.load(fh)
        for section, values in data.items():
            if not hasattr(cfg, section) or not isinstance(values, dict):
                raise ValueError(f"Unknown config section: [{section}]")
            _apply(getattr(cfg, section), values, section)
    elif path:
        raise FileNotFoundError(p)
    validate(cfg)
    return cfg
