"""EarnApp (Bright Data) balance collector.

EarnApp's dashboard API authenticates with the `oauth-refresh-token` cookie that
your browser holds after logging in at earnapp.com/dashboard. To grab it: open
DevTools -> Application -> Cookies -> copy the `oauth-refresh-token` value.

GET /dashboard/api/money returns balance + payment threshold in USD.
"""

from __future__ import annotations

import httpx

from .base import Collector, CollectorResult

MONEY_URL = "https://earnapp.com/dashboard/api/money"
PARAMS = {"appid": "earnapp_dashboard", "version": "1.300.0"}


class EarnAppCollector(Collector):
    app_key = "earnapp"
    display_name = "EarnApp"

    async def fetch(self, credentials: dict[str, str]) -> CollectorResult:
        refresh_token = credentials.get("oauth_refresh_token")
        if not refresh_token:
            return CollectorResult(needs_auth=True, error="missing oauth_refresh_token")

        cookies = {"auth": "1", "oauth-refresh-token": refresh_token}
        try:
            async with httpx.AsyncClient(timeout=20, cookies=cookies) as client:
                resp = await client.get(
                    MONEY_URL,
                    params=PARAMS,
                    headers={"User-Agent": "Mozilla/5.0 beermoney-orchestrator"},
                )
                if resp.status_code in (401, 403):
                    return CollectorResult(needs_auth=True, error="token expired")
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            return CollectorResult(error=f"http error: {exc}")

        balance = float(data.get("balance", 0.0))
        return CollectorResult(
            balance_usd=round(balance, 4),
            currency=data.get("currency", "USD"),
            raw=data,
        )
