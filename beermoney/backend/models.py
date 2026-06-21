"""Database models (SQLModel)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from enum import Enum

from sqlmodel import Field, SQLModel

from . import security


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AppAccount(SQLModel, table=True):
    """A configured account for one passive-income app."""

    id: int | None = Field(default=None, primary_key=True)
    app_key: str = Field(index=True)            # matches apps_registry.yaml key
    label: str = ""                             # user-friendly name / device id
    enabled: bool = True
    container_name: str | None = None           # docker container to control
    # Encrypted JSON blob of credentials, e.g. {"email": "...", "password": "..."}.
    credentials_enc: str = ""
    last_status: str = "unknown"                # ok | auth_error | error | no_api
    created_at: datetime = Field(default_factory=_utcnow)

    def set_credentials(self, creds: dict[str, str]) -> None:
        self.credentials_enc = security.encrypt(json.dumps(creds))

    def get_credentials(self) -> dict[str, str]:
        if not self.credentials_enc:
            return {}
        raw = security.decrypt(self.credentials_enc)
        return json.loads(raw) if raw else {}


class EarningSnapshot(SQLModel, table=True):
    """A point-in-time balance reading for an account."""

    id: int | None = Field(default=None, primary_key=True)
    account_id: int = Field(index=True, foreign_key="appaccount.id")
    app_key: str = Field(index=True)
    balance_usd: float = 0.0
    currency: str = "USD"
    raw: str = ""                               # raw provider payload (json)
    collected_at: datetime = Field(default_factory=_utcnow, index=True)


class AlertLevel(str, Enum):
    info = "info"
    action = "action"        # human intervention required
    warning = "warning"
    error = "error"


class Alert(SQLModel, table=True):
    """A surfaced event. `requires_action` ones are the only times we ping you."""

    id: int | None = Field(default=None, primary_key=True)
    level: AlertLevel = AlertLevel.info
    app_key: str | None = None
    title: str = ""
    message: str = ""
    requires_action: bool = False
    resolved: bool = False
    # De-dupe key so we don't re-alert the same condition every poll.
    dedupe_key: str = Field(default="", index=True)
    created_at: datetime = Field(default_factory=_utcnow, index=True)
