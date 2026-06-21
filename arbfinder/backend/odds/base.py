"""Odds-provider interface: fetch normalized Markets the arb engine understands."""

from __future__ import annotations

from ..arb import Market


class OddsProvider:
    name = "base"

    async def fetch_markets(
        self, sports: list[str], regions: list[str], markets: list[str]
    ) -> list[Market]:
        raise NotImplementedError
