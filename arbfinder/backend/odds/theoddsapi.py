"""The Odds API provider (https://the-odds-api.com).

Aggregates h2h/spreads/totals odds from many bookmakers across regions. Free
tier = 500 requests/month; each sport+regions call costs 1 credit per market.
Get a key at the-odds-api.com and set ODDS_API_KEY in .env.

Region notes for Canada: Ontario's regulated books (bet365, FanDuel, DraftKings,
etc.) surface under the `us`/`uk` regions; there is no dedicated `ca` region, so
configure regions = [us, uk, eu] and filter to books you can actually use.
"""

from __future__ import annotations

import logging

import httpx

from ..arb import Market, Quote

log = logging.getLogger("arbfinder.odds.theoddsapi")
BASE = "https://api.the-odds-api.com/v4"


class TheOddsApiProvider:
    name = "theoddsapi"

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    async def fetch_markets(
        self, sports: list[str], regions: list[str], markets: list[str]
    ) -> list[Market]:
        out: list[Market] = []
        params = {
            "apiKey": self.api_key,
            "regions": ",".join(regions),
            "markets": ",".join(markets),
            "oddsFormat": "decimal",
            "dateFormat": "iso",
        }
        async with httpx.AsyncClient(timeout=25) as client:
            for sport in sports:
                try:
                    resp = await client.get(f"{BASE}/sports/{sport}/odds", params=params)
                    if resp.status_code == 401:
                        log.error("invalid ODDS_API_KEY")
                        break
                    if resp.status_code == 429:
                        log.warning("odds API quota exhausted")
                        break
                    resp.raise_for_status()
                    out.extend(self._parse_sport(sport, resp.json()))
                except httpx.HTTPError as exc:
                    log.warning("fetch failed for %s: %s", sport, exc)
        return out

    @staticmethod
    def _parse_sport(sport: str, events: list[dict]) -> list[Market]:
        markets: list[Market] = []
        for ev in events:
            event_name = f"{ev.get('home_team', '?')} vs {ev.get('away_team', '?')}"
            # market_key -> outcome -> [Quote]
            by_market: dict[str, dict[str, list[Quote]]] = {}
            for bm in ev.get("bookmakers", []):
                book = bm.get("title") or bm.get("key", "?")
                for mk in bm.get("markets", []):
                    mkey = mk.get("key", "h2h")
                    bucket = by_market.setdefault(mkey, {})
                    for oc in mk.get("outcomes", []):
                        name = oc.get("name")
                        price = oc.get("price")
                        if name and price:
                            bucket.setdefault(name, []).append(Quote(book, float(price)))
            for mkey, outcomes in by_market.items():
                markets.append(
                    Market(
                        sport=sport,
                        event=event_name,
                        market=mkey,
                        outcomes=outcomes,
                        commence_time=ev.get("commence_time"),
                    )
                )
        return markets
