"""Offline sample provider: deterministic-ish markets so the app and tests run
with no API key and no network. Includes one obvious arb and one +EV spot.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from ..arb import Market, Quote

BOOKS = ["bet365", "FanDuel", "DraftKings", "Pinnacle", "Bet99", "PointsBet"]


class SampleProvider:
    name = "sample"

    async def fetch_markets(
        self, sports: list[str], regions: list[str], markets: list[str]
    ) -> list[Market]:
        soon = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
        out: list[Market] = []

        # 1) A guaranteed arb: 2.12 / 2.10 across two books (Σ(1/o) < 1).
        out.append(
            Market(
                sport="soccer_epl",
                event="Arsenal vs Chelsea",
                market="h2h",
                commence_time=soon,
                outcomes={
                    "Arsenal": [Quote("bet365", 2.12), Quote("FanDuel", 1.95)],
                    "Chelsea": [Quote("DraftKings", 2.10), Quote("Bet99", 1.98)],
                },
            )
        )

        # 2) A +EV spot vs Pinnacle (sharp): soft book overprices the favourite.
        out.append(
            Market(
                sport="basketball_nba",
                event="Lakers vs Celtics",
                market="h2h",
                commence_time=soon,
                outcomes={
                    "Lakers": [Quote("Pinnacle", 1.90), Quote("PointsBet", 2.05)],
                    "Celtics": [Quote("Pinnacle", 1.95), Quote("PointsBet", 1.80)],
                },
            )
        )

        # 3) Noise: a normal no-arb market so the scanner has something to skip.
        out.append(
            Market(
                sport="icehockey_nhl",
                event="Maple Leafs vs Canadiens",
                market="h2h",
                commence_time=soon,
                outcomes={
                    "Maple Leafs": [Quote("bet365", 1.85), Quote("Bet99", 1.88)],
                    "Canadiens": [Quote("FanDuel", 1.92), Quote("DraftKings", 1.95)],
                },
            )
        )

        # 4) A few jittered markets so the dashboard looks alive.
        rng = random.Random()
        for i in range(3):
            a = round(rng.uniform(1.8, 2.2), 2)
            b = round(rng.uniform(1.8, 2.2), 2)
            out.append(
                Market(
                    sport="soccer_epl",
                    event=f"Team {i}A vs Team {i}B",
                    market="h2h",
                    commence_time=soon,
                    outcomes={
                        "Team A": [Quote(rng.choice(BOOKS), a)],
                        "Team B": [Quote(rng.choice(BOOKS), b)],
                    },
                )
            )
        return out
