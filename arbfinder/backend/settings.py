"""Environment settings (secrets) + config.yaml (scan tuning)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.yaml"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    odds_api_key: str = ""
    database_url: str = f"sqlite:///{ROOT / 'arbfinder.db'}"
    discord_webhook: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""


class ScanConfig(BaseModel):
    provider: str = "sample"
    sports: list[str] = ["soccer_epl"]
    regions: list[str] = ["us", "uk", "eu"]
    markets: list[str] = ["h2h"]
    scan_interval_min: int = 5
    min_arb_pct: float = 0.005
    alert_arb_pct: float = 0.01
    sharp_book: str = "Pinnacle"
    min_ev_pct: float = 0.02
    alert_ev_pct: float = 0.03
    default_total_stake: float = 1000.0
    max_stake_per_bet: float = 500.0
    my_books: list[str] = []


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def get_config() -> ScanConfig:
    if CONFIG_PATH.exists():
        data = yaml.safe_load(CONFIG_PATH.read_text()) or {}
        return ScanConfig(**data)
    return ScanConfig()
