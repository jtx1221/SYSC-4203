"""Collector interface: turn an account's credentials into a balance reading."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class CollectorResult:
    """Outcome of one balance fetch."""

    balance_usd: float = 0.0
    currency: str = "USD"
    raw: dict = field(default_factory=dict)
    needs_auth: bool = False     # credentials invalid/expired -> action alert
    error: str | None = None     # transient failure (network, 5xx)
    supported: bool = True       # False => no API for this app, health-only

    @property
    def status(self) -> str:
        if self.needs_auth:
            return "auth_error"
        if not self.supported:
            return "no_api"
        if self.error:
            return "error"
        return "ok"


class Collector:
    """Base class. Subclasses set `app_key` and implement `fetch`."""

    app_key: str = ""
    display_name: str = ""

    async def fetch(self, credentials: dict[str, str]) -> CollectorResult:
        raise NotImplementedError


class NoApiCollector(Collector):
    """Fallback for apps with no public earnings API (health tracking only)."""

    def __init__(self, app_key: str, display_name: str = "") -> None:
        self.app_key = app_key
        self.display_name = display_name or app_key

    async def fetch(self, credentials: dict[str, str]) -> CollectorResult:
        return CollectorResult(
            supported=False,
            raw={"note": "no public earnings API; tracking container health only"},
        )
