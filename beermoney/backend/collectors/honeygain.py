"""Honeygain balance collector.

Flow:
  1. POST /api/v1/users/tokens  (email+password) -> short-lived JWT
  2. GET  /api/v1/users/balances with Bearer JWT -> credits

Honeygain pays ~US$1 per 1000 credits. Where to get creds: your normal
dashboard.honeygain.com login email + password.
"""

from __future__ import annotations

import httpx

from .base import Collector, CollectorResult

BASE = "https://dashboard.honeygain.com/api/v1"
CREDITS_PER_USD = 1000.0


class HoneygainCollector(Collector):
    app_key = "honeygain"
    display_name = "Honeygain"

    async def fetch(self, credentials: dict[str, str]) -> CollectorResult:
        email = credentials.get("email")
        password = credentials.get("password")
        if not (email and password):
            return CollectorResult(needs_auth=True, error="missing email/password")

        try:
            async with httpx.AsyncClient(timeout=20) as client:
                login = await client.post(
                    f"{BASE}/users/tokens",
                    json={"email": email, "password": password},
                )
                if login.status_code in (401, 403):
                    return CollectorResult(needs_auth=True, error="login rejected")
                login.raise_for_status()
                token = login.json().get("data", {}).get("access_token")
                if not token:
                    return CollectorResult(needs_auth=True, error="no token in response")

                headers = {"Authorization": f"Bearer {token}"}
                bal = await client.get(f"{BASE}/users/balances", headers=headers)
                bal.raise_for_status()
                data = bal.json().get("data", {})
        except httpx.HTTPError as exc:
            return CollectorResult(error=f"http error: {exc}")

        # `data` typically has realtime / payout credit buckets.
        credits = (
            data.get("payout", {}).get("credits")
            or data.get("realtime", {}).get("credits")
            or 0
        )
        usd = round(float(credits) / CREDITS_PER_USD, 4)
        return CollectorResult(balance_usd=usd, currency="USD", raw=data)
