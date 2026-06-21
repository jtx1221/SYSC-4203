"""Configuration and the on-disk app catalog (apps_registry.yaml)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent
REGISTRY_PATH = ROOT / "apps_registry.yaml"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    secret_key: str = "dev-insecure-key-change-me"
    database_url: str = f"sqlite:///{ROOT / 'beermoney.db'}"
    poll_interval_min: int = 30
    default_payout_threshold_usd: float = 20.0

    discord_webhook: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    container_label: str = "beermoney"


class AppSpec(BaseModel):
    """One entry from apps_registry.yaml."""

    key: str
    name: str
    canada_supported: bool = True
    has_api: bool = False
    docker_image: str = ""
    payout_threshold: float | None = None
    credentials: list[str] = []
    notes: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def get_registry() -> dict[str, AppSpec]:
    """Load the catalog into a {key: AppSpec} map."""
    if not REGISTRY_PATH.exists():
        return {}
    data = yaml.safe_load(REGISTRY_PATH.read_text()) or {}
    specs = (AppSpec(**row) for row in data.get("apps", []))
    return {s.key: s for s in specs}


def spec_for(app_key: str) -> AppSpec | None:
    return get_registry().get(app_key)
