"""Read-only Polymarket data: market discovery (Gamma) and order books (CLOB)."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .http import Http, HttpError, RateGate
from .rules import EventSpec, RuleError, parse_event

log = logging.getLogger(__name__)

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
TAG = "daily-temperature"


@dataclass
class Book:
    token_id: str
    bids: list[tuple[float, float]]  # (price, size) best first (descending price)
    asks: list[tuple[float, float]]  # (price, size) best first (ascending price)
    timestamp_ms: int

    @property
    def best_bid(self) -> float | None:
        return self.bids[0][0] if self.bids else None

    @property
    def best_ask(self) -> float | None:
        return self.asks[0][0] if self.asks else None

    def mid(self) -> float | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return (self.best_bid + self.best_ask) / 2.0


def parse_book(d: dict) -> Book:
    bids = sorted(((float(x["price"]), float(x["size"])) for x in d.get("bids") or []), key=lambda x: -x[0])
    asks = sorted(((float(x["price"]), float(x["size"])) for x in d.get("asks") or []), key=lambda x: x[0])
    bids = [b for b in bids if b[1] > 0 and 0 < b[0] < 1]
    asks = [a for a in asks if a[1] > 0 and 0 < a[0] < 1]
    return Book(str(d.get("asset_id")), bids, asks, int(d.get("timestamp") or 0))


class Polymarket:
    def __init__(self, http: Http):
        self.http = http
        self.gamma_gate = RateGate(0.25)
        self.clob_gate = RateGate(0.15)

    # ---------------- Gamma ----------------
    def _events_page(self, params: dict) -> list[dict]:
        self.gamma_gate.wait()
        data = self.http.get_json(f"{GAMMA}/events", params=params)
        if not isinstance(data, list):
            raise RuntimeError(f"unexpected Gamma response: {str(data)[:200]}")
        return data

    def list_events(self, closed: bool, end_date_min: datetime | None = None, max_pages: int = 40) -> list[dict]:
        out: list[dict] = []
        limit = 50
        for page in range(max_pages):
            params = {"tag_slug": TAG, "closed": str(closed).lower(), "limit": limit, "offset": page * limit}
            if end_date_min is not None:
                params["end_date_min"] = end_date_min.strftime("%Y-%m-%dT%H:%M:%SZ")
            batch = self._events_page(params)
            out.extend(batch)
            if len(batch) < limit:
                break
        # de-duplicate (pages can shift while we read them)
        seen, uniq = set(), []
        for e in out:
            if e.get("id") not in seen:
                seen.add(e.get("id"))
                uniq.append(e)
        return uniq

    def open_temperature_events(self) -> tuple[list[EventSpec], dict[str, str]]:
        """Parsed open events, plus {event_id: reason} for events we refuse to trade."""
        specs: list[EventSpec] = []
        rejected: dict[str, str] = {}
        horizon = datetime.now(UTC) - timedelta(days=3)
        for e in self.list_events(closed=False):
            ev_date = e.get("eventDate") or ""
            try:
                if datetime.fromisoformat(ev_date).replace(tzinfo=UTC) < horizon:
                    continue  # stale listing
            except ValueError:
                pass
            try:
                specs.append(parse_event(e))
            except RuleError as exc:
                rejected[str(e.get("id"))] = f"{e.get('title')}: {exc}"
            except (KeyError, TypeError, ValueError) as exc:
                rejected[str(e.get("id"))] = f"{e.get('title')}: malformed ({exc})"
        return specs, rejected

    def get_event(self, event_id: str) -> EventSpec:
        self.gamma_gate.wait()
        data = self.http.get_json(f"{GAMMA}/events/{event_id}")
        return parse_event(data)

    # ---------------- CLOB ----------------
    def books(self, token_ids: list[str]) -> dict[str, Book]:
        out: dict[str, Book] = {}
        ids = list(dict.fromkeys(token_ids))
        for k in range(0, len(ids), 40):
            chunk = ids[k:k + 40]
            self.clob_gate.wait()
            try:
                data = self.http.post_json(f"{CLOB}/books", [{"token_id": t} for t in chunk])
            except HttpError as exc:
                if exc.status == 429:
                    log.warning("CLOB rate limit hit; skipping %d books this cycle", len(chunk))
                    continue
                # one bad token must not blind the bot to every other book: retry one by one
                log.warning("batch book request failed (%s); retrying individually", exc.status)
                data = []
                for t in chunk:
                    self.clob_gate.wait()
                    try:
                        data.append(self.http.get_json(f"{CLOB}/book", params={"token_id": t}))
                    except HttpError:
                        continue
            for d in data or []:
                if not isinstance(d, dict) or not d.get("asset_id"):
                    continue
                b = parse_book(d)
                out[b.token_id] = b
        return out
